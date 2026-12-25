# Decision record (phase D, package D2, 2026-11-25):
# - Plan §1.2: the state runtime's store registry keeps the method names of
#   the legacy ``_StoreRegistry`` that the reused mixins call
#   (``snapshot_ids``, ``snapshot``, ``detach``, ``clear``, ``in``), but it
#   never opens a store on lookup: stores are opened only by the facade's
#   store factory, which this registry records.  ``get`` returns ``None`` for
#   a space without an open store.
# - The facade closes the stores it opened (``detach_space``,
#   ``close_effects``); ``FileStateStore.close`` is idempotent, so the
#   runtime's own close and the local space purge may close them again.
# - Design §2.7 / C1 report §12: the startup scan only reads.  A directory
#   that is not named by a UUID raises ``ORGFS_INVALID_SPACE_DIRECTORY`` as
#   before; a space being purged is skipped as before; ``legacy`` and
#   ``invalid`` directories are refused space by space with
#   ``ORGFS_LAYOUT_UNSUPPORTED`` and are never written; ``v3`` opens.
# - Design §9 R6: an ``uninitialized`` directory and a ``v3`` directory with
#   neither valid owner metadata nor a stored tree are unfinished creations.
#   The runtime deletes them through the local space purge's deletion fence.
# - F1 item 3: a directory holding ``JOIN_MARKER`` is a join that never
#   reached ``complete_join`` (its meta may already name the space and an
#   owner, so the rule above would open it and skip the member and node-gate
#   checks); it is discarded the same way, whatever else it holds.
"""Store registry and startup classification of the state runtime."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
from threading import Lock
from typing import Literal

from pycrdt import Doc, Map

from mobe.core.edge.adapters.storage.replicated_spaces.membership import document_authors, read_member_rows, read_space, row_author
from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_members
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import decode_snapshot
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import TREE_NODES_ROOT, parse_tree_row
from mobe.core.edge.adapters.storage.replicated_spaces.state import (
    FileStateStore,
    apply_stored_update,
    has_document_payload,
    is_space_directory_name,
    space_directory_kind,
)

from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import (
    DISCARD_PREFIX,
    DOCS_DIR,
    JOIN_MARKER,
    PENDING_FILE,
    TEMP_SUFFIX,
    document_paths,
    temp_path,
)

KEPT_JOIN_PREFIX = ".join-kept-"
UNFINISHED_JOIN_GUIDE = "docs/guides/orgfs-unfinished-join.md"
ORG_INVITATION_STEPS = (
    "ask an owner of the organization for an invitation, then choose 「用邀请链接加入」 in the app "
    "or run `mobe org join <invitation link>`"
)
_OWN_NAMES = frozenset({
    JOIN_MARKER, DOCS_DIR, "checkout", "space.json", "space.json.tmp",
    "meta.state", "meta.state.tmp", "meta.delta", "tree.state", "tree.state.tmp", "tree.delta",
})
_JOIN_TEMP_NAME = re.compile(rf"\.{re.escape(JOIN_MARKER)}\.[a-z0-9_]{{8}}\.tmp")
ScanVerdict = Literal["open", "refuse", "keep-join", "discard", "invalid-name", "skip", "unavailable"]


@dataclass(frozen=True, slots=True)
class ScanEntry:
    """One directory under ``spaces/`` and what the startup scan does with it."""

    path: Path
    verdict: ScanVerdict
    reason: str | None = None


class StateStoreRegistry:
    """The open ``FileStateStore`` of every space, keyed by space id."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._stores: dict[str, FileStateStore] = {}

    def record(self, space_id: str, store: FileStateStore) -> FileStateStore:
        with self._lock:
            self._stores[space_id] = store
        return store

    def get(self, space_id: str, default: object = None) -> FileStateStore | None:
        with self._lock:
            return self._stores.get(space_id)  # type: ignore[return-value]

    def __contains__(self, space_id: object) -> bool:
        with self._lock:
            return space_id in self._stores

    def snapshot_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._stores)

    def snapshot(self) -> tuple[FileStateStore, ...]:
        with self._lock:
            return tuple(self._stores.values())

    def detach(self, space_id: str, *, expected: object | None = None) -> FileStateStore | None:
        with self._lock:
            if expected is not None and self._stores.get(space_id) is not expected:
                return None
            return self._stores.pop(space_id, None)

    def clear(self) -> None:
        with self._lock:
            self._stores.clear()


def _decode(update: bytes | None) -> Doc:
    document = Doc()
    if update is not None:
        apply_stored_update(document, update)
    return document


def marked_replica_recovery(path: Path, author: str) -> Literal["marker", "join", "restore"]:
    """The least step that opens a kept marked replica: deleting the marker, joining again, or a restore."""
    try:
        if space_directory_kind(path) != "v3":
            return "restore"
        with closing(FileStateStore.open_catalog_preview(path, require_docs=True)) as store:
            admission = store.load_admission()
            if admission is not None:
                decode_snapshot(admission, path.name)
            rows = _decode(store.load("tree", repair_tail=False)).get(TREE_NODES_ROOT, type=Map).to_py() or {}
            meta = _decode(store.load("meta", repair_tail=False))
        root = parse_tree_row(rows["root"]) if "root" in rows else None
        if not read_space(meta).get("owner") or root is None or root.get("kind") != "dir" or root.get("deleted"):
            return "join"
        kept = (path.parent / f"{KEPT_JOIN_PREFIX}{path.name}").exists(follow_symlinks=False)
        return "join" if kept and author not in read_members(meta) else "marker"
    except OSError:
        return "join"
    except Exception:
        return "restore"


def _catalog_name(path: Path) -> str:
    """The name in the catalog of a space directory that may not be open; empty when it cannot be read."""

    try:
        if space_directory_kind(path) != "v3":
            return ""
        with closing(FileStateStore.open_catalog_preview(path, require_docs=True)) as store:
            return str(read_space(_decode(store.load("meta", repair_tail=False))).get("name", ""))
    except Exception:
        return ""


def _is_acl_name(name: str) -> bool:
    return name.startswith("group-") and name.endswith("-acl")


def acl_directory_id(spaces_root: Path, name: str) -> str | None:
    """The directory space of the organization whose ACL space is called ``name``; None when unknown here."""

    org = name.removesuffix("-acl")
    key = org.removeprefix("group-")
    if is_space_directory_name(key):
        return key
    found = [path.name for path in spaces_root.iterdir() if is_space_directory_name(path.name) and _catalog_name(path) == org]
    return found[0] if len(found) == 1 else None


def _opens(path: Path) -> bool:
    markers = (path / JOIN_MARKER, path.parent / f"{KEPT_JOIN_PREFIX}{path.name}")
    return bool(_catalog_name(path)) and not any(marker.exists(follow_symlinks=False) for marker in markers)


def join_commands(*space_ids: str) -> str:
    return ", then ".join(f"`mobe org fs space join {space_id}`" for space_id in space_ids)


def org_join_message(spaces_root: Path, space_id: str, name: str) -> str:
    """What to do when a space of an organization cannot be joined by its id now."""

    directory = acl_directory_id(spaces_root, name) if _is_acl_name(name) else None
    if directory is None:
        return f"this space belongs to an organization and is joined with it: {ORG_INVITATION_STEPS}"
    return (
        "this space is opened after the directory space of its organization. While another member is online, run "
        f"{join_commands(directory, space_id)}. Without a membership, {ORG_INVITATION_STEPS}"
    )


def _join_again_step(path: Path) -> str:
    name = _catalog_name(path)
    directory = acl_directory_id(path.parent, name) if _is_acl_name(name) else path.name
    if directory is None:
        return f"To open it again, {ORG_INVITATION_STEPS}"
    ids = (path.name,) if directory == path.name or _opens(path.parent / directory) else (directory, path.name)
    return f"Join again: while another member is online, run {join_commands(*ids)}; a current member needs no new invitation"


def unfinished_join_message(path: Path, author: str) -> str:
    recovery = marked_replica_recovery(path, author)
    message = "local data was kept, but an unfinished join was found, so the space was not opened. "
    if recovery == "restore":
        return message + "Restore the missing or damaged files of the space directory"
    message += _join_again_step(path)
    if recovery == "marker":
        message += (
            ". Only as a last resort, when no other member can come online, "
            f"follow {UNFINISHED_JOIN_GUIDE} in the public mobe repository on GitHub"
        )
    return message


def join_has_local_writes(path: Path, author: str) -> bool:
    """Whether a marked replica may hold local writes; one that cannot be read or explained counts."""
    try:
        if any(path.glob("admission.json*")) or any(
            file.exists(follow_symlinks=False) for file in (path / PENDING_FILE, temp_path(path / PENDING_FILE))
        ):
            return True
        if any(child.name not in _OWN_NAMES and not _JOIN_TEMP_NAME.fullmatch(child.name) for child in path.iterdir()):
            return True
        if space_directory_kind(path) == "uninitialized":
            return has_document_payload(path) or any(
                child.name not in {JOIN_MARKER, "space.json", DOCS_DIR} for child in path.iterdir()
            )
        with closing(FileStateStore.open_catalog_preview(path, require_docs=True)) as store:
            meta = _decode(store.load("meta", repair_tail=False))
            if read_space(meta).get("modifiedBy") == author or any(
                row.added_by == author for row in read_member_rows(meta).values()
            ):
                return True
            has_docs = has_document_payload(path)
            listed: set[str] = set()
            rows = _decode(store.load("tree", repair_tail=False)).get(TREE_NODES_ROOT, type=Map).to_py() or {}
            for wire in rows.values():
                row = parse_tree_row(wire)
                if row is None:
                    raise ValueError("invalid tree row")
                if row_author(row) == author:
                    return True
                doc_id = row.get("doc_id")
                if has_docs and isinstance(doc_id, str):
                    listed.update(file.name for file in document_paths(path, doc_id))
                    if author in document_authors(_decode(store.preview_content(doc_id))):
                        return True
            if has_docs and any(file.name.removesuffix(TEMP_SUFFIX) not in listed for file in (path / DOCS_DIR).iterdir()):
                return True
    except Exception:
        return True
    return False


def _classify_space(path: Path, purging: set[str], author: str, known: set[str] | None) -> ScanEntry:
    name = path.name
    if name in purging or (name.startswith(DISCARD_PREFIX) and is_space_directory_name(name.removeprefix(DISCARD_PREFIX))):
        return ScanEntry(path, "skip")
    valid_name = is_space_directory_name(name)
    if valid_name and (path.parent / f"{KEPT_JOIN_PREFIX}{name}").exists(follow_symlinks=False):
        return ScanEntry(path, "keep-join")
    if not stat.S_ISDIR(path.lstat().st_mode):
        return ScanEntry(path, "skip")
    if not valid_name:
        return ScanEntry(path, "invalid-name")
    with os.scandir(path) as children:
        next(children, None)
    if (path / JOIN_MARKER).exists(follow_symlinks=False):
        if known is None or name in known or join_has_local_writes(path, author):
            return ScanEntry(path, "keep-join")
        return ScanEntry(path, "discard", "join-in-progress")
    kind = space_directory_kind(path)
    if kind == "v3":
        return ScanEntry(path, "open")
    if kind == "legacy":
        return ScanEntry(path, "refuse", "legacy-journal")
    if kind == "invalid":
        return ScanEntry(path, "refuse", "unknown-space-json")
    if has_document_payload(path):
        return ScanEntry(path, "refuse", "owner-metadata-missing")
    return ScanEntry(path, "discard", "uninitialized")


def metadata_absent(path: Path) -> bool:
    """Tell whether no file of the space metadata exists in this directory."""

    for file in document_paths(path, "meta"):
        try:
            file.lstat()
        except FileNotFoundError:
            continue
        return False
    return True


def has_creation_payload(path: Path) -> bool:
    """Tell whether a creation or join wrote anything into this space directory."""

    files = (*document_paths(path, "meta"), *document_paths(path, "tree"), path / PENDING_FILE)
    for file in (*files, *(temp_path(file) for file in files)):
        try:
            file.lstat()
        except FileNotFoundError:
            continue
        return True
    return has_document_payload(path)


def classify_spaces(spaces_root: Path, purging: set[str], author: str, known: set[str] | None) -> tuple[ScanEntry, ...]:
    """Classify every directory under ``spaces_root`` without changing any."""

    try:
        paths = sorted(spaces_root.iterdir())
    except FileNotFoundError:
        return ()
    entries: list[ScanEntry] = []
    for path in paths:
        try:
            entries.append(_classify_space(path, purging, author, known))
        except OSError as error:
            if not is_space_directory_name(path.name):
                raise
            entries.append(ScanEntry(path, "unavailable", str(error)))
    return tuple(entries)


__all__ = [
    "JOIN_MARKER", "ScanEntry", "ScanVerdict", "StateStoreRegistry", "classify_spaces", "has_creation_payload", "metadata_absent",
]
