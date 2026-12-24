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
        self._changed: dict[str, None] = {}
        self._markers: dict[str, tuple[int, int]] = {}
        self._swept_at: float | None = None
        self.reads = 0
        self.listings = 0

    def changed(self, cell_id: str) -> None:
        """The file was written or replicated: the next ``known_cells`` reads it.  Takes no lock and reads nothing."""

        self._changed[cell_id] = None

    def cell_entries(self, cell_id: str) -> tuple[RecordEntry, ...]:
        """Every entry of one conversation, bodies included; raises ``RecordUnavailable``."""

        return self.read_cell(cell_id).entries

    def read_cell(self, cell_id: str) -> CellRead:
        """Confirmed entries with bodies and whether the document has pending content."""

        with self._lock:
            fs, spaces = self._open()
            return self._list_cell(fs, spaces, cell_id, with_bodies=True)

    def known_cells(self) -> dict[str, tuple[RecordEntry, ...]]:
        """Every known conversation's entries without bodies; raises ``RecordUnavailable``."""

        with self._lock:
            return self._known()

    def _known(self) -> dict[str, tuple[RecordEntry, ...]]:
        fs, spaces = self._open()
        for cell_id in list(self._changed):
            self._changed.pop(cell_id, None)
            self._pending_cells.add(cell_id)
        markers = self._index_markers()
        now = self._clock()
        if self._swept_at is None or now - self._swept_at >= self._sweep_s:
            self._sweep(fs, spaces)
            self._swept_at = now
        else:
            changed = {
                cell_id for cell_id, marker in markers.items()
                if self._markers.get(cell_id) != marker
            }
            for cell_id in sorted(changed | self._pending_cells):
                self._list_cell(fs, spaces, cell_id)
        self._markers = markers
        return {
            cell_id: tuple(
                entry
                for key in sorted(keys)
                for entry in self._light.get(key, ("", ()))[1]
                if entry.cell_id == cell_id
            )
            for cell_id, keys in self._cells.items()
        }

    def visibility(self, keys: Collection[str], cells: Collection[str] | None = None) -> dict[str, bool | None]:
        """Whether *keys* take part in each known conversation, or in *cells* alone.

        ``None`` means that the file cannot be read now; a conversation with no message is left out.  Asking for
        all of them raises ``RecordUnavailable``.  Named cells are read one by one, so an unreadable file does not
        hold back another, and the next ``known_cells`` includes them.
        """

        if cells is None:
            with self._lock:
                known = self._known()
                found = {cell: CellRead(entries, cell in self._pending_cells) for cell, entries in known.items()}
        else:
            found = {cell: self._read_or_pending(cell) for cell in sorted(cells)}
        return {cell: bool(visible_messages(read.entries, keys)) or (None if read.pending else False)
                for cell, read in found.items() if read.entries or read.pending}

    def _read_or_pending(self, cell_id: str) -> CellRead:
        try:
            return self.read_cell(cell_id)
        except RecordUnavailable:
            return CellRead((), True)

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
        return self._refresh(fs, cell_id, found, with_bodies=with_bodies)

    def _sweep(self, fs: Any, spaces: Sequence[str]) -> None:
        found = self._files_under(fs, spaces, self._base)
        for cell_id in set(self._cells) - found.keys():
            self._refresh(fs, cell_id, {})
        for cell_id, files in found.items():
            self._refresh(fs, cell_id, files)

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
        text = str(content)
        try:
            entries = tuple(parse_records(text).values())
            overlays = parse_block_overlays(decode_blocks(text))
        except RecordUnavailable:
            raise
        except Exception as error:  # noqa: BLE001 - another device wrote it; what it broke is this file alone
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
