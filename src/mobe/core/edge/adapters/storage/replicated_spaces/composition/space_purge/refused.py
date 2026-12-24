"""Checks before a local replica that could not be opened is removed."""

from __future__ import annotations

from pathlib import Path
import re
import stat

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import StateTree, new_client_id
from mobe.core.edge.adapters.storage.replicated_spaces.membership.authorship import row_author
from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_members, read_space
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import parse_tree_row
from mobe.core.edge.adapters.storage.replicated_spaces.state import FileStateStore, apply_stored_update
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import (
    DOCS_DIR, JOIN_MARKER, LAYOUT_VERSION, PENDING_FILE, SPACE_FILE, has_document_payload, read_space_json, temp_path,
)
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import BlobError
from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError
from mobe.kernel import parse_user_uri, path_is_reparse


_REFUSED_CATALOG_DIRS = frozenset({DOCS_DIR, "checkout"})
_REFUSED_CATALOG_FILES = frozenset({
    SPACE_FILE, "space.json.tmp", "admission.json", "admission.json.tmp",
    "meta.state", "meta.state.tmp", "meta.delta", "tree.state", "tree.state.tmp", "tree.delta",
})
_JOIN_TEMP_NAME = re.compile(rf"\.{re.escape(JOIN_MARKER)}\.[a-z0-9_]{{8}}\.tmp")
_PURGE_REFUSAL_MESSAGES = {
    "space-busy": "Another action is using this space or a space beside it. Try again in a moment.",
    "local-tree-author": "This device holds changes you made in this space, so it cannot be purged.",
    "unknown-tree-author": "This device cannot tell who made some of the changes in this space, so it cannot be purged.",
    "unreadable-purge-tree": "The file list of this space cannot be read on this device, so it cannot be purged.",
    "unreadable-purge-metadata": "The details of this space cannot be read on this device, so it cannot be purged.",
    "local-content": "This device holds content for this space, so it cannot be purged.",
    "pending-write": "This device has unfinished changes in this space, so it cannot be purged.",
    "conflicting-purge-metadata": "The owner of this space cannot be confirmed on this device, so it cannot be purged.",
    "unreadable-purge-content": "This device cannot check whether it holds content for this space, so it cannot be purged.",
    "unreadable-acl-binding": "This device cannot check whether an organization still uses this space, so it cannot be purged.",
    "refusal-no-longer-matches": (
        "This space changed after the daemon started, so it cannot be purged. Restart the daemon and check it again."
    ),
}


class RefusedSpacePurge:
    @staticmethod
    def _purge_refusal(space_id: str, reason: str) -> OrgFsError:
        return OrgFsError("space-purge-refused", {
            "spaceId": space_id, "reason": reason, "message": _PURGE_REFUSAL_MESSAGES[reason],
        })

    def _name_missing_space_file(self, space_id: str, error: OrgFsError) -> OrgFsError:
        path = self._spaces_root / space_id
        if (
            error.message == error.code or error.details.get("reason") in ("unreadable-acl-binding", "space-busy")
            or not path.is_dir() or (path / SPACE_FILE).exists(follow_symlinks=False)
        ):
            return error
        message = f"{error.message} The file space.json is missing. Put it back and restart the daemon."
        return OrgFsError(error.code, {**error.details, "message": message})

    def _validate_refused_tree(self, space_id: str, path: Path, reason: str) -> bool:
        """Validate every row and return whether the tree has any rows."""
        try:
            update = FileStateStore.preview_purge_document(path, "tree", refusal=reason)
            tree = StateTree(client_id=new_client_id())
            if update is not None:
                apply_stored_update(tree.doc, update)
            rows = [parse_tree_row(value) for value in tree.nodes.values()]
            if any(row is None for row in rows) or any(parse_tree_row(move) is None for move in tree.moves):
                raise ValueError("unreadable tree entry")
        except (OSError, StoreError, TypeError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-purge-tree") from error
        authors = {parse_user_uri(row_author(row) or "") for row in rows if row is not None}
        local = parse_user_uri(self.author) if isinstance(self.author, str) else None
        if local is None or None in authors:
            raise self._purge_refusal(space_id, "unknown-tree-author")
        if local in authors:
            raise self._purge_refusal(space_id, "local-tree-author")
        digests = {digest for row in rows if row is not None and isinstance(digest := row.get("blob_hash"), str) and digest}
        try:
            has_blobs = self.blobs.references(space_id) or any(self.blobs.contains(digest) for digest in sorted(digests))
        except (BlobError, OSError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-purge-content") from error
        if has_blobs:
            raise self._purge_refusal(space_id, "local-content")
        return bool(rows)

    def _validate_refused_storage_entries(self, space_id: str, path: Path) -> None:
        try:
            for entry in path.iterdir():
                if entry.name in {PENDING_FILE, temp_path(path / PENDING_FILE).name}:
                    raise self._purge_refusal(space_id, "pending-write")
                observed = entry.lstat()
                if entry.name in _REFUSED_CATALOG_DIRS:
                    if not stat.S_ISDIR(observed.st_mode) or path_is_reparse(observed):
                        reason = "local-content" if entry.name == DOCS_DIR else "unreadable-purge-content"
                        raise self._purge_refusal(space_id, reason)
                elif (
                    not stat.S_ISREG(observed.st_mode) or path_is_reparse(observed)
                    or (entry.name not in _REFUSED_CATALOG_FILES and not _JOIN_TEMP_NAME.fullmatch(entry.name))
                ):
                    raise self._purge_refusal(space_id, "unreadable-purge-content")
            if has_document_payload(path):
                raise self._purge_refusal(space_id, "local-content")
            layout = read_space_json(path)
            if isinstance(layout, dict) and "layoutVersion" in layout:
                version = layout["layoutVersion"]
                if type(version) is not int or version != LAYOUT_VERSION:
                    raise self._purge_refusal(space_id, "unreadable-purge-content")
            replica = self._space_storage_paths(space_id)[1]
            try:
                observed = replica.lstat()
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(observed.st_mode) or path_is_reparse(observed) or next(replica.iterdir(), None) is not None:
                raise self._purge_refusal(space_id, "unreadable-purge-content")
        except OSError as error:
            raise self._purge_refusal(space_id, "unreadable-purge-content") from error

    def _validate_refused_purge_catalog(self, space_id: str, path: Path, reason: str) -> object:
        self._check_fresh_join(space_id)
        if self._kept_join_marker(space_id).exists(follow_symlinks=False):
            raise self._kept_join_refusal(space_id)
        self._validate_refused_storage_entries(space_id, path)
        try:
            meta = self._preview_space_meta(path, refusal=reason, require_complete=True)
            raw = read_space(meta)
            members = read_members(meta)
        except (OSError, StoreError, TypeError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-purge-metadata") from error
        owner = raw.get("owner")
        if raw.get("spaceId", space_id) != space_id or (reason == "owner-metadata-missing" and owner not in (None, "")):
            raise self._purge_refusal(space_id, "refusal-no-longer-matches")
        if not self._validate_refused_tree(space_id, path, reason):
            self._require_local_purge_owner(space_id, owner)
            self._validate_purge_members(space_id, members)
        elif owner not in (None, ""):
            owner_user = parse_user_uri(owner) if isinstance(owner, str) else None
            if owner_user is None or owner_user == parse_user_uri(self.author):
                raise self._purge_refusal(space_id, "conflicting-purge-metadata")
        return raw.get("name")
