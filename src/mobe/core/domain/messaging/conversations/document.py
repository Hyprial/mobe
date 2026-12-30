"""Direct conversation block-file reads, cached by space, path and version.

Index changes refresh locally recorded files. A periodic sweep discovers
other devices and a pending file is checked again on every refresh.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobe.core.domain.messaging.conversations.merge import visible_messages
from mobe.core.domain.messaging.conversations.record.blocks import (
    ROOT,
    SUFFIX,
    block_path,
    decode_blocks,
    parse_records,
)
from mobe.core.domain.messaging.conversations.record.contracts import (
    RecordEntry,
    RecordUnavailable,
)
from mobe.core.domain.messaging.conversations.record.kinds import (
    BlockOverlays,
    EMPTY_OVERLAYS,
    merge_overlays,
    parse_block_overlays,
)
from mobe.core.runtime.ports import StorageError
from mobe.kernel import ORGFS_CONTENT_PENDING

SWEEP_S = 30.0
FULL_CACHE_FILES = 32
INDEX_TIMEOUT_S = 1.0
FileKey = tuple[str, str]
Spaces = Callable[[Any], Sequence[str]]


def _file_cell(path: str, base: str) -> str | None:
    prefix = base + "/"
    if not path.startswith(prefix + "c.") or not path.endswith(SUFFIX):
        return None
    key = path[len(prefix):-len(SUFFIX)]
    return key if "/" not in key else None


@dataclass(frozen=True)
class CellRead:
    entries: tuple[RecordEntry, ...]
    pending: bool
    overlays: BlockOverlays = EMPTY_OVERLAYS


class ConversationDocuments:
    """Reads a conversation's record files as one document per id."""

    def __init__(
        self,
        *,
        fs: Callable[[], Any],
        spaces: Spaces,
        index: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        sweep_s: float = SWEEP_S,
    ) -> None:
        self._fs = fs
        self._spaces = spaces
        self._index = None if index is None else Path(index)
        self._clock = clock
        self._sweep_s = sweep_s
        self._base = ROOT
        self._lock = threading.Lock()
        self._light: dict[FileKey, tuple[str, tuple[RecordEntry, ...]]] = {}
        self._full: OrderedDict[FileKey, tuple[str, tuple[RecordEntry, ...], BlockOverlays]] = (
            OrderedDict()
        )
        self._cells: dict[str, set[FileKey]] = {}
        self._pending_cells: set[str] = set()
        self._markers: dict[str, tuple[int, int]] = {}
        self._swept_at: float | None = None
        self.reads = 0
        self.listings = 0

    def cell_entries(self, cell_id: str) -> tuple[RecordEntry, ...]:
        """Every entry of one conversation, bodies included; raises ``RecordUnavailable``."""

        return self.read_cell(cell_id).entries

    def read_cell(self, cell_id: str) -> CellRead:
        """Confirmed entries with bodies and whether the document has pending content."""

        with self._lock:
            fs, spaces = self._open()
            return self._list_cell(fs, spaces, cell_id, with_bodies=True)

    def watch_cells(self, keys: Collection[str]) -> dict[str, bool | None]:
        """Refresh the subscription baseline, reporting unreadable documents individually."""
        with self._lock:
            fs, spaces = self._open()
            unreadable: set[str] = set()
            self._sweep(fs, spaces, unreadable=unreadable)
            cells = self._cached_cells()
            unreadable.update(self._pending_cells)
        visibility: dict[str, bool | None] = {
            cell: bool(visible_messages(entries, keys)) for cell, entries in cells.items()
        }
        visibility.update(dict.fromkeys(unreadable))
        return visibility

    def known_cells(self, *, unreadable: set[str] | None = None) -> dict[str, tuple[RecordEntry, ...]]:
        """Return bodyless entries. Supply a set to collect and omit failed cells."""

        with self._lock:
            fs, spaces = self._open()
            markers = self._index_markers()
            now = self._clock()
            if self._swept_at is None or now - self._swept_at >= self._sweep_s:
                self._sweep(fs, spaces, unreadable=unreadable)
                self._swept_at = now
            else:
                changed = {
                    cell_id for cell_id, marker in markers.items()
                    if self._markers.get(cell_id) != marker
                }
                for cell_id in sorted(changed | self._pending_cells):
                    try:
                        self._list_cell(fs, spaces, cell_id)
                    except RecordUnavailable:
                        if unreadable is None:
                            raise
                        self._defer_cell(fs, cell_id, unreadable)
            self._markers = markers
            return self._cached_cells()

    def _cached_cells(self) -> dict[str, tuple[RecordEntry, ...]]:
        return {
            cell_id: tuple(
                entry
                for key in sorted(keys)
                for entry in self._light.get(key, ("", ()))[1]
                if entry.cell_id == cell_id
            )
            for cell_id, keys in self._cells.items()
        }

    def _open(self) -> tuple[Any, tuple[str, ...]]:
        try:
            fs = self._fs()
            spaces = tuple(self._spaces(fs))
        except RecordUnavailable:
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure falls back to the queue
            raise RecordUnavailable(str(getattr(error, "code", type(error).__name__))) from error
        return fs, spaces

    def _listing(self, fs: Any, space: str, path: str) -> tuple[Any, ...]:
        self.listings += 1
        try:
            return tuple(fs.listdir(space, path, recursive=False))
        except StorageError as error:
            if error.code == "unknown-doc":
                return ()
            raise RecordUnavailable(str(error.code)) from error
        except Exception as error:  # noqa: BLE001 - any OrgFS failure falls back to the queue
            raise RecordUnavailable(type(error).__name__) from error

    def _files_under(
        self, fs: Any, spaces: Sequence[str], path: str
    ) -> dict[str, dict[FileKey, str]]:
        found: dict[str, dict[FileKey, str]] = {}
        for space in spaces:
            for node in self._listing(fs, space, path):
                if getattr(node, "kind", None) != "doc":
                    continue
                cell_id = _file_cell(str(node.path), self._base)
                if cell_id is not None:
                    found.setdefault(cell_id, {})[(space, str(node.path))] = str(node.version)
        return found

    def _list_cell(
        self, fs: Any, spaces: Sequence[str], cell_id: str, *, with_bodies: bool = False
    ) -> CellRead:
        path = block_path(cell_id)
        found = {}
        for space in spaces:
            try:
                found[(space, path)] = str(fs.stat(space, path).version)
            except StorageError as error:
                if error.code != "unknown-doc":
                    raise RecordUnavailable(str(error.code)) from error
            except OSError as error:
                raise RecordUnavailable(type(error).__name__) from error
        return self._refresh(fs, cell_id, found, with_bodies=with_bodies)

    def _defer_cell(self, fs: Any, cell_id: str, unreadable: set[str]) -> None:
        self._refresh(fs, cell_id, {})
        self._pending_cells.add(cell_id)
        unreadable.add(cell_id)

    def _sweep(self, fs: Any, spaces: Sequence[str], *, unreadable: set[str] | None = None) -> None:
        found = self._files_under(fs, spaces, self._base)
        for cell_id in (self._cells.keys() | self._pending_cells) - found.keys():
            self._refresh(fs, cell_id, {})
        for cell_id, files in found.items():
            try:
                self._refresh(fs, cell_id, files)
            except RecordUnavailable:
                if unreadable is None:
                    raise
                self._defer_cell(fs, cell_id, unreadable)

    def _refresh(
        self, fs: Any, cell_id: str, files: dict[FileKey, str], *, with_bodies: bool = False
    ) -> CellRead:
        for key in self._cells.get(cell_id, set()) - files.keys():
            self._light.pop(key, None)
            self._full.pop(key, None)
        entries: list[RecordEntry] = []
        overlay_sets: list[BlockOverlays] = []
        pending = False
        for (space, path), version in sorted(files.items()):
            known = self._light.get((space, path))
            if not with_bodies and known is not None and known[0] == version:
                continue
            file = self._full_file(fs, space, path, version)
            if file is None:
                pending = True
            elif with_bodies:
                file_entries, file_overlays = file
                entries.extend(entry for entry in file_entries if entry.cell_id == cell_id)
                overlay_sets.append(file_overlays)
        if files:
            self._cells[cell_id] = set(files)
        else:
            self._cells.pop(cell_id, None)
        if pending:
            self._pending_cells.add(cell_id)
        else:
            self._pending_cells.discard(cell_id)
        overlays = merge_overlays(overlay_sets) if overlay_sets else EMPTY_OVERLAYS
        return CellRead(tuple(entries), pending, overlays)

    def _full_file(
        self, fs: Any, space: str, path: str, version: str
    ) -> tuple[tuple[RecordEntry, ...], BlockOverlays] | None:
        key = (space, path)
        cached = self._full.get(key)
        if cached is not None and cached[0] == version:
            self._full.move_to_end(key)
            return cached[1], cached[2]
        self.reads += 1
        try:
            content, read_version = fs.read_text(space, path)
        except StorageError as error:
            if error.code not in {"unknown-doc", ORGFS_CONTENT_PENDING}:
                raise RecordUnavailable(str(error.code)) from error
            self._light.pop(key, None)
            self._full.pop(key, None)
            return None if error.code == ORGFS_CONTENT_PENDING else ((), EMPTY_OVERLAYS)
        except Exception as error:  # noqa: BLE001 - any OrgFS failure falls back to the queue
            raise RecordUnavailable(type(error).__name__) from error
        try:
            text = str(content)
            entries = tuple(parse_records(text).values())
            overlays = parse_block_overlays(decode_blocks(text))
        except (TypeError, ValueError, OverflowError, RecursionError) as error:
            raise RecordUnavailable("invalid-block-document") from error
        self._light[key] = (
            str(read_version), tuple(dataclasses.replace(entry, body=b"") for entry in entries)
        )
        self._full[key] = (str(read_version), entries, overlays)
        self._full.move_to_end(key)
        while len(self._full) > FULL_CACHE_FILES:
            self._full.popitem(last=False)
        return entries, overlays

    def _index_markers(self) -> dict[str, tuple[int, int]]:
        if self._index is None or not self._index.is_file():
            return {}
        try:
            uri = f"{self._index.resolve().as_uri()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=INDEX_TIMEOUT_S)) as db:
                rows = db.execute(
                    "SELECT cell_id, COUNT(*), MAX(rowid) FROM records "
                    "WHERE cell_id IS NOT NULL GROUP BY cell_id"
                ).fetchall()
        except sqlite3.Error:
            return dict(self._markers)
        return {str(row[0]): (int(row[1]), int(row[2])) for row in rows}


__all__ = ["FULL_CACHE_FILES", "SWEEP_S", "ConversationDocuments"]
