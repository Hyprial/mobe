"""Reclaim pending shared blobs against all local, committed space projections."""

from contextlib import ExitStack
from pathlib import Path
import stat
import time

from mobe.kernel import path_is_reparse

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.state import is_space_directory_name
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import DISCARD_PREFIX, REFUSED_PURGE_GUARD_PREFIX


_RECLAIM_BATCH = 32
_RECLAIM_WINDOW = 0.010
_RECLAIM_DURABILITY_WAIT = 0.050
_UNREGISTERED_REASONS = (
    "uninitialized", "meta-without-space-root", "join-in-progress", "join-incomplete", "orphan-kept-marker",
    "space-discard-incomplete",
)


class _ReclaimDeferred(Exception):
    pass


class RuntimeBlobReclaims:
    def _register_spaces(self, *space_ids: str) -> None:
        """Queue IDs for the ledger and submit what is still unwritten, without waiting."""
        with self.facade._lock:
            self._remember_known_spaces(space_ids)
            with self._resource_lock:
                retiring = frozenset(self._purging_spaces)
            self._known_spaces.flush(self.blobs, retiring=retiring)

    def _remember_known_spaces(self, space_ids: tuple[str, ...]) -> None:
        self._known_spaces.pending.update(space_ids)
        if self._known_space_ids is not None:
            self._known_space_ids.update(space_ids)

    def _refuse_lost_space(self, space_id: str) -> None:
        detail = (
            "this space is on the list of local spaces, but its data is missing or empty. "
            "Until it is back and the daemon was restarted, or it is purged, unused content is kept for all spaces. "
            f"If it is no longer needed, run `mobe org fs purge run {space_id}`"
        )
        self._refuse_space_io(space_id, detail, reason="space-inventory-unavailable")

    def _guard_listed_space(self, space_id: str) -> None:
        """Refuse before the directory of a known space is removed or made anew.

        A new space under a lost ID would count as open, and content of the lost one could be deleted.
        If the list cannot be read now, the IDs of this run and every existing directory are protected.
        """
        known = self._is_known_space(space_id)
        if known:
            with self.facade._lock:
                if not self.facade.has_refused_space(space_id):
                    self._refuse_lost_space(space_id)
                self.facade._raise_space_refusal(space_id)
        if known is None and (self._spaces_root / space_id).exists(follow_symlinks=False):
            raise self._unreadable_list_refusal(space_id)

    def _is_known_space(self, space_id: str) -> bool | None:
        """Whether the space is on the list or waits for it; None if the list cannot tell now.

        The waiting IDs are read before the list: an ID leaves them only after it was written there.
        """
        with self.facade._lock:
            waiting = space_id in self._known_spaces.pending
            remembered = space_id in (self._known_space_ids or ())
        known = self.blobs.known_space_ids()
        if waiting or (known is None and remembered):
            return True
        return None if known is None else space_id in known

    @staticmethod
    def _unreadable_list_refusal(space_id: str) -> OrgFsError:
        return OrgFsError("unavailable", {
            "spaceId": space_id, "reason": "space-inventory-unavailable",
            "message": "the list of local spaces cannot be read, so nothing was removed; restart the daemon",
        })

    def _guard_join_without_content(self, space_id: str) -> None:
        missing = not (self._spaces_root / space_id).exists(follow_symlinks=False)
        if self.facade._existing_space(space_id) is None and (
            missing or self._can_discard_uninitialized(space_id) or self._leftover_directory(space_id)
        ):
            self._guard_listed_space(space_id)

    def _retire_known_space(self, space_id: str) -> None:
        """Take a removed space off the list; if that fails, it counts as known and deletion stays paused."""
        with self.facade._lock:
            self._known_spaces.retire(space_id)
            if self._known_space_ids is not None:
                self._known_space_ids.discard(space_id)
        try:
            self.blobs.retire_known_space(space_id)
        except Exception:
            with self.facade._lock:
                self._remember_known_spaces((space_id,))
            raise

    def _forget_discarded_space(self, space_id: str) -> None:
        """Finish a removal that a crash interrupted; if that fails, the space stays listed and is shown as lost."""
        try:
            if space_id not in (self._known_space_ids or ()) or self._replica_exists(space_id):
                return
            saved = self._saved_checkout_ids()
            if space_id in saved:
                self._write_checkout_config(saved - {space_id})
            self._retire_known_space(space_id)
        except Exception as error:
            self._log("warn", "orgfs.space.removal-unfinished", spaceId=space_id, detail=str(error))

    def _maintain_known_spaces(self) -> None:
        self._register_spaces()
        self._retry_blob_reclaims()

    def _begin_known_spaces(self) -> None:
        saved = self._saved_checkout_ids()
        self._known_spaces.pending.update(saved)
        known = self.blobs.known_space_ids(timeout=1.0)
        self._known_space_ids = None if known is None else set(known | saved)
        self.facade._on_space_published = self._register_spaces

    def _complete_known_spaces(self) -> None:
        """Finish the startup inventory without the IDs this start removed; an unreadable list pauses deletion until the next start.

        Rows that another process adds later need no refusal: the reclaim transaction reads the table itself.
        """
        known = self._known_space_ids
        skipped = _UNREGISTERED_REASONS if known is not None else (*_UNREGISTERED_REASONS, "kept-join-incomplete")
        with self.facade._lock:
            refused = self.facade._refused_spaces
            listed = (known or set()) | self._known_spaces.pending
            for space_id in listed - self.facade._spaces.keys() - refused.keys() - self._purging_spaces:
                self._refuse_lost_space(space_id)
            self._register_spaces(*(
                space_id for space_id, (_code, details) in refused.items()
                if details.get("reason") not in skipped and (space_id in listed or self._replica_exists(space_id))
            ))
            self._known_spaces.complete = known is not None
        if known is None:
            self._log("warn", "orgfs.space.inventory-unavailable", detail="shared content is kept until the next start")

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
        inventory = self._known_spaces
        if not inventory.complete:
            raise _ReclaimDeferred("space-inventory-incomplete")
        if inventory.pending:
            self._register_spaces()
        if inventory.pending:
            raise _ReclaimDeferred("space-registration-pending")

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
            if path.name.startswith(DISCARD_PREFIX) and is_space_directory_name(path.name.removeprefix(DISCARD_PREFIX)):
                raise _ReclaimDeferred("discard-in-progress")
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
            result = self.blobs.try_reclaim(tuple(unused), tuple(retained), deadline, opened=frozenset(projections))
            if result is None:
                raise _ReclaimDeferred("blob-lane-busy")
        processed, receipt = result
        if not self.blobs.reclaim_finished(receipt, _RECLAIM_DURABILITY_WAIT):
            raise _ReclaimDeferred("blob-durability-busy")
        if receipt.result is False:
            raise _ReclaimDeferred("space-inventory-unavailable")
        return processed
