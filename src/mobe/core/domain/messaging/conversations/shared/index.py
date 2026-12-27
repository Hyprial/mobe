# What is new on this device (design rule 5):
# - One row in ``entries`` says both "seen here" and "to be handled": it is
#   written in one durable transaction, once per entry ID, and only then is
#   anyone told.  Before it, a power cut means the entry is found again; after
#   it, the message stays unhandled until its reader is done, and is never a new
#   message again.
# - ``seq`` is the order of arrival, for entries written here and received alike.
#   ``(file, key)`` is unique and AUTOINCREMENT never reuses a number.  It is
#   device-local and never enters the shared file; message times play no part.
# - Nothing is lost: an entry reaches the file first and this table second, and
#   the first use of a conversation in a process compares all keys of the file
#   with the table (``missing``).  That repairs a crash or a lost notification
#   between the two steps.
# - A reader's position is moved only by ``done``, after the work.  A message the
#   reader has replied to is handled whatever the position says, so an older copy
#   of this table does not bring it back.  Other messages handled since that copy
#   come again: rather twice than never.
# - The position in this table is the only record of what a reader is done with but
#   has not replied to; the file does not hold it until #2698.  So this table is no
#   mere cache: when all of it is lost, every such message comes again, old ones
#   too, and none is left out.  Entries, message numbers and the operations of
#   ``send``, ``edit`` and ``recall`` are in the file and are read from it again; of
#   ``mark`` the latest ones are, of ``done`` none.
# - A position names a row and carries that row's random ``mark``.  A table that
#   was lost or restored has other marks for new rows, so a position it did not
#   give out is refused instead of pointing at the wrong entry.
# - WAL with FULL, as in the inbox: a commit is one flush to disk and survives a
#   power cut.
# - ``complete`` is set once every conversation file has been compared, and is lost
#   with the table.  From then on each operation of this device is recorded when
#   it is written, so the table alone proves that an operation ID is unused.
# - An entry of unknown kind is looked at again each time the index is opened, so
#   that it counts as new once a later version can read it.
"""Device-local arrival order, lookups and reading positions of conversations."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import secrets
import sqlite3
import threading

from mobe.core.domain.messaging.conversations.ids import endpoint_key
from mobe.core.domain.messaging.conversations.shared.entries import MARK, MESSAGE, OVERLAYS, Entry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, mark TEXT NOT NULL,
    file TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL, at INTEGER NOT NULL,
    author TEXT NOT NULL, author_key TEXT NOT NULL, peer TEXT, target TEXT, mentions TEXT NOT NULL,
    writer TEXT, n INTEGER,
    UNIQUE (file, key));
CREATE INDEX IF NOT EXISTS entries_key ON entries(key);
CREATE INDEX IF NOT EXISTS entries_time ON entries(file, at, key);
CREATE INDEX IF NOT EXISTS entries_target ON entries(file, target) WHERE target IS NOT NULL;
CREATE INDEX IF NOT EXISTS entries_writer ON entries(file, writer, n) WHERE writer IS NOT NULL;
CREATE TABLE IF NOT EXISTS positions (
    reader TEXT NOT NULL, file TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY (reader, file));
CREATE TABLE IF NOT EXISTS old_ids (old TEXT PRIMARY KEY, file TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, content TEXT NOT NULL, message TEXT);
"""
_OVERLAY = "({})".format(", ".join(f"'{kind}'" for kind in OVERLAYS))


@dataclass(frozen=True, slots=True)
class Arrived:
    """One message in arrival order."""

    file: str
    key: str
    sender: str
    to: str | None
    mentions: tuple[str, ...]
    position: str


class ArrivalIndex:
    """SQLite index of the entries this device has; one connection, one lock."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=5.0)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "PRAGMA synchronous=FULL -- durability: FULL -- what is handled must not come again after a power cut"
        )
        self._db.executescript(_SCHEMA)
        with self._transaction() as db:
            db.execute("DELETE FROM entries WHERE kind = ''")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._db:
            yield self._db

    def _rows(self, query: str, values: Sequence[object]) -> list[tuple]:
        with self._lock:
            return self._db.execute(query, values).fetchall()

    def complete(self) -> bool:
        """Whether every conversation was compared since this table was made."""

        return self._rows("PRAGMA user_version", ())[0][0] == 1

    def set_complete(self) -> None:
        with self._transaction() as db:
            db.execute("PRAGMA user_version = 1")

    def missing(self, file: str, keys: Iterable[str]) -> list[str]:
        known = {key for (key,) in self._rows("SELECT key FROM entries WHERE file = ?", (file,))}
        return [key for key in keys if key not in known]

    def add(self, file: str, entries: Iterable[Entry]) -> list[str]:
        """Give each entry not seen before the next place; return the keys with new entries or mark operations.

        Entries found at the same moment take their places by message time.  The
        operations a mark carries are recorded with it.
        """

        ordered = sorted(entries, key=lambda entry: (entry.at, entry.key))
        added: list[str] = []
        with self._transaction() as db:
            for entry in ordered:
                message = entry.kind == MESSAGE
                found = db.execute(
                    "INSERT INTO entries"
                    "(mark, file, key, kind, at, author, author_key, peer, target, mentions, writer, n) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(file, key) DO NOTHING",
                    (
                        secrets.token_hex(8), file, entry.key, entry.kind, entry.at, entry.by,
                        endpoint_key(entry.by), entry.fields.get("to") if message else None, entry.target,
                        "\n".join(entry.fields.get("mentions", ())) if message else "",
                        entry.fields["writer"] if message else None, entry.fields["n"] if message else None,
                    ),
                )
                new = found.rowcount == 1
                if entry.kind == MARK:
                    new = self._adopt(db, entry) or new
                if new:
                    added.append(entry.key)
        return added

    def adopt(self, mark: Entry) -> bool:
        """Record the operations a mark in the file was set with; True when any were new."""

        with self._transaction() as db:
            return self._adopt(db, mark)

    def _adopt(self, db: sqlite3.Connection, mark: Entry) -> bool:
        added = False
        for item in mark.fields["operations"]:
            operation, _, content = item.partition(".")
            found = db.execute(
                "INSERT INTO operations VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING",
                (operation, content, mark.target),
            )
            added = added or found.rowcount == 1
        return added

    def last_number(self, file: str, writer: str) -> int:
        """The highest number this writer gave a message of the file, or 0."""

        return self._rows("SELECT COALESCE(MAX(n), 0) FROM entries WHERE file = ? AND writer = ?", (file, writer))[0][0]

    def ends(self, file: str) -> list[tuple[str, str]]:
        """The two ends each message of a private conversation names."""

        return self._rows(
            "SELECT DISTINCT author, peer FROM entries WHERE file = ? AND peer IS NOT NULL", (file,)
        )

    def link(self, old: str, file: str) -> None:
        """Remember the file an old ``c.`` id stands for."""

        with self._transaction() as db:
            db.execute("INSERT OR IGNORE INTO old_ids VALUES (?, ?)", (old, file))

    def linked(self, old: str) -> str | None:
        """The file an old ``c.`` id stands for, or None."""

        found = self._rows("SELECT file FROM old_ids WHERE old = ?", (old,))
        return found[0][0] if found else None

    def locate(self, key: str) -> str | None:
        """The file an entry is in, or None."""

        found = self._rows("SELECT file FROM entries WHERE key = ?", (key,))
        return found[0][0] if found else None

    def overlays(self, file: str, messages: Sequence[str]) -> list[str]:
        """Keys of the edits, recalls and marks of the given messages."""

        found: list[str] = []
        for start in range(0, len(messages), 500):
            part = messages[start:start + 500]
            rows = self._rows(
                f"SELECT key FROM entries WHERE file = ? AND target IN ({','.join('?' * len(part))}) "
                f"AND kind IN {_OVERLAY}", (file, *part),
            )
            found += [key for (key,) in rows]
        return found

    def replies(self, file: str, message: str) -> list[str]:
        return [key for (key,) in self._rows(
            "SELECT key FROM entries WHERE file = ? AND target = ? AND kind = ? ORDER BY at, key",
            (file, message, MESSAGE),
        )]

    def page(self, file: str, *, before: str | None, after: str | None, limit: int) -> list[str] | None:
        """Keys by time, oldest first; None when the bounding message is unknown."""

        bound = before or after
        clause, values = "", [file]
        if bound:
            found = self._rows("SELECT at FROM entries WHERE file = ? AND key = ?", (file, bound))
            if not found:
                return None
            clause = f"AND (at, key) {'<' if before else '>'} (?, ?)"
            values += [found[0][0], bound]
        forward = after is not None
        direction = "ASC" if forward else "DESC"
        keys = [key for (key,) in self._rows(
            f"SELECT key FROM entries WHERE file = ? AND kind NOT IN {_OVERLAY} {clause} "
            f"ORDER BY at {direction}, key {direction} LIMIT ?", (*values, limit),
        )]
        return keys if forward else keys[::-1]

    def unprocessed(self, reader: str, file: str | None) -> list[Arrived]:
        """Messages of others the reader is not done with and has not replied to, as they arrived."""

        me = endpoint_key(reader)
        rows = self._rows(
            "SELECT e.file, e.key, e.author, e.peer, e.mentions, e.seq, e.mark FROM entries e "
            "LEFT JOIN positions p ON p.reader = ? AND p.file = e.file "
            "WHERE e.kind = ? AND e.author_key <> ? AND e.seq > COALESCE(p.seq, 0) AND (? IS NULL OR e.file = ?) "
            "AND NOT EXISTS (SELECT 1 FROM entries r "
            "WHERE r.file = e.file AND r.target = e.key AND r.kind = ? AND r.author_key = ?) ORDER BY e.seq",
            (me, MESSAGE, me, file, file, MESSAGE, me),
        )
        return [
            Arrived(name, key, author, peer, tuple(mentions.split("\n")) if mentions else (), f"{seq}.{mark}")
            for name, key, author, peer, mentions, seq, mark in rows
        ]

    def place(self, position: str) -> tuple[str, str] | None:
        """The file and entry a position stands for; None if it was not given out here."""

        seq, _, mark = position.partition(".")
        if not seq.isascii() or not seq.isdigit() or len(seq) > 18:
            return None
        found = self._rows("SELECT file, key FROM entries WHERE seq = ? AND mark = ?", (int(seq), mark))
        return found[0] if found else None

    def advance(self, reader: str, position: str, operation: str, content: str) -> None:
        """Move the reader forward in the file of a valid position, never back."""

        seq = int(position.partition(".")[0])
        with self._transaction() as db:
            db.execute(
                "INSERT INTO positions(reader, file, seq) SELECT ?, file, seq FROM entries WHERE seq = ? "
                "ON CONFLICT(reader, file) DO UPDATE SET seq = MAX(seq, excluded.seq)",
                (endpoint_key(reader), seq),
            )
            db.execute("INSERT OR IGNORE INTO operations VALUES (?, ?, NULL)", (operation, content))

    def operation(self, operation: str) -> tuple[str, str | None] | None:
        """What a ``done`` or ``mark`` said and the message it marked, or None."""

        found = self._rows("SELECT content, message FROM operations WHERE id = ?", (operation,))
        return found[0] if found else None

    def close(self) -> None:
        with self._lock:
            self._db.close()
