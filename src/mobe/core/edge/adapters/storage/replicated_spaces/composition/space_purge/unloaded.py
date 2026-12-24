"""Removal of a known space that is not open, without a purge intent.

A replayed intent would delete a directory that was put back in the meantime.
Until its row is gone the space stays known; an interrupted removal is finished
by the next start, or repeated by the user.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.space_purge.refused import (
    _JOIN_TEMP_NAME, _REFUSED_CATALOG_DIRS, _REFUSED_CATALOG_FILES,
)
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import (
    DOCS_DIR, JOIN_MARKER, SPACE_FILE, has_document_payload, space_directory_kind,
)

if TYPE_CHECKING:
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.space_purge import _DeletionFence

    Fences = tuple[_DeletionFence, _DeletionFence]


class UnloadedSpacePurge:
    def _replica_exists(self, space_id: str) -> bool:
        return any(path.exists(follow_symlinks=False) for path in self._space_storage_paths(space_id))

    def _purge_lost_space(self, space_id: str) -> bool:
        """Remove a known space that is missing, empty or only an unfinished join."""
        known = self._is_known_space(space_id)
        if known is None and not self._replica_exists(space_id):
            raise self._unreadable_list_refusal(space_id)
        return bool(known) and self._remove_lost_space(space_id)

    def _names_without_content(self, space_id: str, fences: Fences) -> set[str] | None:
        """Return what the space directory holds, or None if that may be content."""
        from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import join_has_local_writes

        path, replica = (fence.path for fence in fences)
        try:
            if fences[1].target_identity is not None and any(replica.iterdir()):
                return None
            if fences[0].target_identity is None:
                return set()
            names = {child.name for child in path.iterdir()}
            if self._kept_join_marker(space_id).exists(follow_symlinks=False):
                return None
            if JOIN_MARKER in names:
                ours = _REFUSED_CATALOG_DIRS | _REFUSED_CATALOG_FILES | {JOIN_MARKER}
                unknown = any(name not in ours and not _JOIN_TEMP_NAME.fullmatch(name) for name in names)
                return None if unknown or join_has_local_writes(path, self.author) else names
            known = names <= {SPACE_FILE, DOCS_DIR} and space_directory_kind(path) in {"v3", "uninitialized"}
            return names if known and not has_document_payload(path) else None
        except OSError:
            return None

    def _remove_lost_space(self, space_id: str) -> bool:
        with self._resource_lock:
            marked = space_id in self._purging_spaces
            self._purging_spaces.add(space_id)
        try:
            self._wait_for_space_lifecycle(space_id)
            with self._lock_refused_purge_catalogs(space_id):
                self._guard_pending_discard(space_id)
                with self.facade._lock:
                    if space_id in self.facade._spaces or space_id in self.facade._pending_abandons:
                        raise self._purge_refusal(space_id, "space-busy")
                fences = self._space_storage_fences(space_id)
                names = self._names_without_content(space_id, fences)
                if names is None:
                    return False
                retired = self._retire_space_directory(fences[0], space_id) if names else fences[0]
            self._remove_fenced_tree(fences[1], space_id, empty_only=True)
            self._remove_fenced_tree(retired, space_id, has_checkout=bool(names), empty_only=not names)
            self._clear_orphan_kept_marker(space_id)
            self._clear_refused_purge_guard(space_id)
            if self._replica_exists(space_id):
                raise self._purge_refusal(space_id, "refusal-no-longer-matches")
            self._retire_known_space(space_id)
        except Exception as error:
            if isinstance(error, OrgFsError) and error.details.get("reason") != "deletion-race":
                raise
            raise OrgFsError("space-purge-incomplete", {
                "spaceId": space_id, "resumable": False,
                "message": f"{error}. The space is still on the list of local spaces. "
                "Restart the daemon to finish the removal. If the space is still listed then, run the purge again.",
            }) from error
        finally:
            if not marked:
                self._release_purge_mark(space_id)
        with self.facade._lock:
            self.facade._refused_spaces.pop(space_id, None)
        if space_id in self._saved_checkout_ids():
            try:
                self._write_checkout_config()
            except OSError as error:
                self._log("warn", "orgfs.checkout.save-failed", spaceId=space_id, detail=str(error))
        self._retry_blob_reclaims()
        return True
