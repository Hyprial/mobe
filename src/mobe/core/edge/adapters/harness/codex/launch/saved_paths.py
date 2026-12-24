"""Correct the conversation paths Codex remembers after its home was moved (#2673).

Codex keeps an absolute path to each conversation file in ``state_<n>.sqlite``.
Measured with 0.177.3: once CODEX_HOME has been renamed, ``thread/resume`` answers
"no rollout found" although the file is there; 0.144.4 finds it by itself. The path
is corrected rather than the database deleted, because Codex keeps more there than
paths, and rather than a link left at the old place, because an older mobe refuses
to start with such a link.

This runs before every start in the new folder, while no program uses it. A start
in the old folder skips it: another program may still be running there. A path is corrected
only when it lies outside this home and the same file exists inside it, so a start
that was interrupted after the rename is repaired by the next one. A database
without the expected table is left alone, and one that is damaged or locked is
logged and skipped: it may be a leftover Codex no longer reads. In the worst case
Codex reports the conversation as missing, and nothing is lost.

A move to another device is ``strict``: it passes ``new_path``, which knows where the
old home went, and fails if a row misses a conversation that is in this folder or in
``apart``, another folder this database is used with. It opens no database that is a link.
"""

from __future__ import annotations

import logging
import sqlite3
import stat
from collections.abc import Callable, Iterable
from contextlib import closing
from pathlib import Path

from mobe.core.runtime.ports.interface import MoveError, scan_session_files

_LOGGER = logging.getLogger(__name__)
_FOLDERS = ("sessions", "archived_sessions")


def correct_saved_paths(home: Path, new_path: Callable[[str], str | None] = lambda saved: None, *, strict: bool = False,
                        apart: Iterable[Path] = ()) -> None:
    places = (*(home / folder for folder in _FOLDERS), *apart)
    for database in sorted(home.glob("state_*.sqlite")):
        if strict and not stat.S_ISREG(database.lstat().st_mode):
            raise MoveError(f"{database} is not a regular file")
        try:
            with closing(sqlite3.connect(database, timeout=2)) as connection, connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
                if not {"id", "rollout_path"} <= columns:
                    if strict:
                        raise sqlite3.DatabaseError("it has no list of conversations")
                    continue
                rows = connection.execute("SELECT id, rollout_path FROM threads").fetchall()
                moved = [(str(path), key) for key, saved in rows if (path := _moved_file(home, saved, new_path)) is not None]
                if moved:
                    connection.executemany("UPDATE threads SET rollout_path = ? WHERE id = ?", moved)
                rows = connection.execute("SELECT id, rollout_path FROM threads").fetchall() if strict else ()
                for key, saved in rows:
                    if not Path(saved or "").is_file() and _holds(places, key):
                        raise sqlite3.DatabaseError(f"it looks for conversation {key} at {saved}")
        except sqlite3.Error as error:
            if strict:
                raise MoveError(f"Cannot correct the conversation paths in {database}: {error}") from error
            _LOGGER.warning("Codex conversation paths not corrected in %s: %s", database.name, error)


def _holds(places: Iterable[Path], key: object) -> bool:
    return any(scan_session_files(place, lambda name: name.endswith(f"{key}.jsonl"), depth=None) for place in places)


def _moved_file(home: Path, saved: object, new_path: Callable[[str], str | None]) -> Path | None:
    if not isinstance(saved, str) or not saved or Path(saved).is_relative_to(home):
        return None
    known = new_path(saved)
    if known is not None and Path(known).is_file():
        return Path(known)
    parts = Path(saved).parts
    start = max((index for index, part in enumerate(parts) if part in _FOLDERS), default=None)
    if start is None or ".." in parts:
        return None
    here = home.joinpath(*parts[start:])
    return here if here.is_file() else None
