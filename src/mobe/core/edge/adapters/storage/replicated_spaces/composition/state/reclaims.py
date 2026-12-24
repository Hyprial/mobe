"""Reclaim pending shared blobs against all local, committed space projections."""

from contextlib import ExitStack
from pathlib import Path
import stat
import time

from mobe.kernel import path_is_reparse

from mobe.core.edge.adapters.storage.replicated_spaces.state import is_space_directory_name
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import DISCARD_PREFIX, REFUSED_PURGE_GUARD_PREFIX


_RECLAIM_BATCH = 32
_RECLAIM_WINDOW = 0.010
_RECLAIM_DURABILITY_WAIT = 0.050


class _ReclaimDeferred(Exception):
    pass


class RuntimeBlobReclaims:
    def _retry_blob_reclaims(self) -> None:
        remaining = self.blobs.pending_reclaim_count()
        if not remaining or not self._blob_reclaim_lock.acquire(blocking=False):
            return
        try:
            self._check_before_reclaim_listing()
            budget = remaining
            wrapped = False
            incomplete = False
            while budget > 0 and self.blobs.pending_reclaim_count():
                batch = self._next_reclaim_page(min(budget, _RECLAIM_BATCH))
                if not batch:
                    if wrapped or not self._blob_reclaim_cursor:
                        break
                    self._blob_reclaim_cursor = ""
                    wrapped = True
                    continue
                self._blob_reclaim_cursor = batch[0]
                processed = self._reclaim_blob_batch(batch)
                if processed == len(batch):
                    self._blob_reclaim_cursor = batch[-1]
                else:
                    incomplete = True
                budget -= max(1, processed)
                if not processed:
                    break
            if not self.blobs.pending_reclaim_count():
                self._blob_reclaim_cursor = ""
            elif incomplete:
                raise _ReclaimDeferred("batch-incomplete")
        except _ReclaimDeferred as exc:
            self._log("debug", "orgfs.blob.reclaim-deferred", count=self.blobs.pending_reclaim_count(), reason=str(exc))
        except Exception as exc:
            self._log("warn", "orgfs.blob.reclaim-deferred", count=self.blobs.pending_reclaim_count(), reason=type(exc).__name__)
        finally:
            self._blob_reclaim_lock.release()

    def _check_before_reclaim_listing(self) -> None:
        facade = self.facade
        if not facade._lock.acquire(blocking=False):
            raise _ReclaimDeferred("facade-busy")
        try:
            self._require_settled_blob_projections()
        finally:
            facade._lock.release()

    def _next_reclaim_page(self, limit: int) -> tuple[str, ...]:
        if self._blob_reclaim_page is None:
            self._blob_reclaim_page = self.blobs.request_reclaim_page(self._blob_reclaim_cursor, limit)
        if self._blob_reclaim_page is None:
            raise _ReclaimDeferred("blob-lane-busy")
        try:
            page = self.blobs.read_reclaim_page(self._blob_reclaim_page)
        except Exception:
            self._blob_reclaim_page = None
            raise
        if page is None:
            raise _ReclaimDeferred("blob-list-busy")
        self._blob_reclaim_page = None
        return page

    def _reclaim_blob_indexes(self):
        facade = self.facade
        if not facade._lock.acquire(blocking=False):
            raise _ReclaimDeferred("facade-busy")
        try:
            self._require_settled_blob_projections()
            projections = {
                space_id: (space, facade._registries.get(space_id), facade._space_locks.get(space_id))
                for space_id, space in facade._spaces.items()
            }
        finally:
            facade._lock.release()
        indexes = {}
        for space_id, (space, registry, lock) in projections.items():
            if lock is None or registry is None:
                raise _ReclaimDeferred("space-unloaded")
            if not lock.acquire(blocking=False):
                raise _ReclaimDeferred("space-busy")
            try:
                if registry.broken or registry.suspect:
                    raise _ReclaimDeferred("space-unreadable")
                if not facade._has_committed_tree_root(space):
                    raise _ReclaimDeferred("catalog-incomplete")
                indexes[space_id] = facade._bound_index(space, registry)
            finally:
                lock.release()
        return projections, indexes

    def _require_settled_blob_projections(self) -> None:
        facade = self.facade
        if facade._refused_spaces:
            raise _ReclaimDeferred("space-refused")
        if facade._beginning_joins or facade._joining or facade._pending_abandons:
            raise _ReclaimDeferred("join-in-progress")
        if facade._detached_spaces.intersection(facade._spaces):
            raise _ReclaimDeferred("space-detaching")

    def _check_blob_space_directories(self) -> None:
        facade = self.facade
        root = Path(self._spaces_root)
        try:
            metadata = root.lstat()
        except FileNotFoundError:
            raise _ReclaimDeferred("spaces-missing") from None
        if not stat.S_ISDIR(metadata.st_mode) or path_is_reparse(metadata):
            raise _ReclaimDeferred("space-unreadable")
        directories = set()
        for path in root.iterdir():
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode) or path_is_reparse(metadata):
                raise _ReclaimDeferred("space-unreadable")
            if stat.S_ISDIR(metadata.st_mode) and not any(
                path.name.startswith(prefix) and is_space_directory_name(path.name.removeprefix(prefix))
                for prefix in (DISCARD_PREFIX, REFUSED_PURGE_GUARD_PREFIX)
            ):
                directories.add(path.name)
            elif is_space_directory_name(path.name):
                raise _ReclaimDeferred("space-unreadable")
        if facade._spaces.keys() != directories:
            raise _ReclaimDeferred("space-unloaded")

    def _reclaim_blob_batch(self, batch: tuple[str, ...]) -> int:
        projections, indexes = self._reclaim_blob_indexes()
        facade = self.facade
        with ExitStack() as locks:
            if not facade._lock.acquire(blocking=False):
                raise _ReclaimDeferred("facade-busy")
            locks.callback(facade._lock.release)
            self._require_settled_blob_projections()
            if facade._spaces.keys() != projections.keys():
                raise _ReclaimDeferred("space-set-changed")
            for space_id, (space, registry, lock) in projections.items():
                if lock is None or facade._space_locks.get(space_id) is not lock or not lock.acquire(blocking=False):
                    raise _ReclaimDeferred("space-busy")
                locks.callback(lock.release)
                if (
                    facade._spaces[space_id] is not space
                    or facade._registries.get(space_id) is not registry
                    or registry.broken
                    or registry.suspect
                    or registry.doc_index is not indexes[space_id]
                    or not facade._has_committed_tree_root(space)
                ):
                    raise _ReclaimDeferred("projection-changed")
            self._check_blob_space_directories()
            deadline = time.monotonic() + _RECLAIM_WINDOW
            retained, unused = [], []
            for index, digest in enumerate(batch):
                if index and time.monotonic() >= deadline:
                    break
                bucket = retained if any(index.has_blob(digest) for index in indexes.values()) else unused
                bucket.append(digest)
            result = self.blobs.try_reclaim(tuple(unused), tuple(retained), deadline)
            if result is None:
                raise _ReclaimDeferred("blob-lane-busy")
        processed, receipt = result
        if not self.blobs.reclaim_finished(receipt, _RECLAIM_DURABILITY_WAIT):
            raise _ReclaimDeferred("blob-durability-busy")
        return processed
