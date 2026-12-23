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

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from threading import Lock
from typing import Literal

from mobe.core.edge.adapters.storage.replicated_spaces.state import (
    FileStateStore,
    has_document_payload,
    is_space_directory_name,
    space_directory_kind,
)

from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import DISCARD_PREFIX, JOIN_MARKER

KEPT_JOIN_PREFIX = ".join-kept-"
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


def _classify_space(path: Path, purging: set[str]) -> ScanEntry:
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


def classify_spaces(spaces_root: Path, purging: set[str]) -> tuple[ScanEntry, ...]:
    """Classify every directory under ``spaces_root`` without changing any."""

    try:
        paths = sorted(spaces_root.iterdir())
    except FileNotFoundError:
        return ()
    entries: list[ScanEntry] = []
    for path in paths:
        try:
            entries.append(_classify_space(path, purging))
        except OSError as error:
            if not is_space_directory_name(path.name):
                raise
            entries.append(ScanEntry(path, "unavailable", str(error)))
    return tuple(entries)


__all__ = ["JOIN_MARKER", "ScanEntry", "ScanVerdict", "StateStoreRegistry", "classify_spaces"]
