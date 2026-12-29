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
# - A reader's position is moved only by ``done``, after the work.  What a reader
#   is done with is also in the conversation file, in its progress or as a reply,
#   and is handled whatever the position says.  So when this table is lost, or an
#   older copy takes its place, that does not come again; ``progress.py`` names
#   the exceptions.
# - Entries, message numbers and the operations of ``send``, ``edit`` and
#   ``recall`` are in the file and are read from it again; of ``mark`` the latest
#   ones are, of ``done`` none.
# - The position is only the latest place a reader is done with.  What it is not
#   done with before that is in its progress (``skipped``), and ``waiting`` adds it.
# - A position given out names a row and carries that row's random ``mark``.  A table that
#   was lost or restored has other marks for new rows, so a position it did not
#   give out is refused instead of pointing at the wrong entry.
# - WAL with FULL, as in the inbox: a commit is one flush to disk and survives a
#   power cut.
# - ``complete`` is set once every conversation file has been compared, and is lost
#   with the table.  From then on each operation of this device is recorded when
#   it is written, so the table alone proves that an operation ID is unused.
# - An entry of unknown kind is looked at again each time the index is opened, so
#   that it counts as new once a later version can read it.
# - Marks and progress are the entries whose value changes, so they are read again
#   at a comparison (``adopt``); ``versions`` keeps a digest of the progress seen
#   last, which tells a change from a repeat.  Two threads that record at once may
#   leave the older digest, and the next comparison then tells once too often.
# - An interruption in a progress entry gets a row of its own, which no entry of
#   the file has, under the ID of its notice.  Its sender so finds it in arrival
#   order like a message, and ``done`` settles it like one; what is settled is
#   only in the sender's progress, so ``waiting`` returns every notice.
# - Not measured: how long the checks of single messages (``repeated``) take
#   after this table was made again for a long conversation.
"""Device-local arrival order, lookups and reading positions of conversations."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import secrets
import sqlite3
import threading

from mobe.core.domain.messaging.conversations.ids import endpoint_key
from mobe.core.domain.messaging.conversations.shared.entries import (
    MARK,
    MESSAGE,
    OVERLAYS,
    PROGRESS,
    Entry,
    encode,
    token,
)
from mobe.core.domain.messaging.conversations.shared.progress import NOTICE, notice_id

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
CREATE INDEX IF NOT EXISTS entries_progress ON entries(file) WHERE kind = 'progress';
CREATE TABLE IF NOT EXISTS versions (
    file TEXT NOT NULL, key TEXT NOT NULL, content TEXT NOT NULL, PRIMARY KEY (file, key));
CREATE TABLE IF NOT EXISTS positions (
    reader TEXT NOT NULL, file TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY (reader, file));
CREATE TABLE IF NOT EXISTS old_ids (old TEXT PRIMARY KEY, file TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, content TEXT NOT NULL, message TEXT);
"""
_OVERLAY = "({})".format(", ".join(f"'{kind}'" for kind in OVERLAYS))
_HIDDEN = "({})".format(", ".join(f"'{kind}'" for kind in (*OVERLAYS, PROGRESS, NOTICE)))

_ARRIVED = (
    "SELECT e.file, COALESCE(m.key, e.key), COALESCE(m.author, e.author), e.peer, e.mentions, e.seq, e.mark, "
    f"e.writer, e.n, CASE e.kind WHEN '{NOTICE}' THEN e.key END FROM entries e "
    f"LEFT JOIN entries m ON e.kind = '{NOTICE}' AND m.file = e.file AND m.key = e.target AND m.kind = '{MESSAGE}' "
)
_GIVEN = f"(e.kind = '{MESSAGE}' OR m.key IS NOT NULL)"


@dataclass(frozen=True, slots=True)
class Arrived:
    """One message in arrival order; ``notice`` names the row that says it was interrupted."""

    file: str
    key: str
    sender: str
    to: str | None
    mentions: tuple[str, ...]
    seq: int
    position: str
    writer: str = ""
    n: int = 0
    notice: str | None = None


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
        """Give each entry not seen before the next place; return the keys that are new or changed.

        Entries found at the same moment take their places by message time, and
        progress after them.  What a mark or progress carries is recorded with it.
        """

        ordered = sorted(entries, key=lambda entry: (entry.kind == PROGRESS, entry.at, entry.key))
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
                if entry.kind in (MARK, PROGRESS):
                    new = self._adopt(db, file, entry) or new
                if new:
                    added.append(entry.key)
        return added

    def adopt(self, file: str, entry: Entry) -> bool:
        """Record what a mark or progress in the file says now; True when any of it was new."""

        with self._transaction() as db:
            return self._adopt(db, file, entry)

    def _adopt(self, db: sqlite3.Connection, file: str, entry: Entry) -> bool:
        return self._adopt_mark(db, entry) if entry.kind == MARK else self._adopt_progress(db, file, entry)

    def _adopt_progress(self, db: sqlite3.Connection, file: str, progress: Entry) -> bool:
        for message in progress.fields["interrupted"]:
            db.execute(
                "INSERT INTO entries(mark, file, key, kind, at, author, author_key, target, mentions) "
                "VALUES (?, ?, ?, ?, 0, ?, ?, ?, '') ON CONFLICT(file, key) DO NOTHING",
                (
                    secrets.token_hex(8), file, notice_id(message, progress.by), NOTICE,
                    progress.by, endpoint_key(progress.by), message,
                ),
            )
        return db.execute(
            "INSERT INTO versions VALUES (?, ?, ?) ON CONFLICT(file, key) DO UPDATE SET content = excluded.content "
            "WHERE content <> excluded.content", (file, progress.key, token(encode(progress.fields))),
        ).rowcount == 1

    def _adopt_mark(self, db: sqlite3.Connection, mark: Entry) -> bool:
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

    def progress(self, file: str) -> list[str]:
        """Keys of the progress of every reader of the file."""

        return [key for (key,) in self._rows("SELECT key FROM entries WHERE file = ? AND kind = 'progress'", (file,))]

    def repliers(self, file: str, messages: Sequence[str]) -> set[tuple[str, str]]:
        """Each of the given messages with the endpoint key of everyone who replied to it."""

        found: set[tuple[str, str]] = set()
        for start in range(0, len(messages), 500):
            part = messages[start:start + 500]
            found.update(self._rows(
                f"SELECT target, author_key FROM entries WHERE file = ? AND target IN ({','.join('?' * len(part))}) "
                "AND kind = ?", (file, *part, MESSAGE),
            ))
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
            found = self._rows(
                f"SELECT at FROM entries WHERE file = ? AND key = ? AND kind NOT IN {_HIDDEN}", (file, bound))
            if not found:
                return None
            clause = f"AND (at, key) {'<' if before else '>'} (?, ?)"
            values += [found[0][0], bound]
        forward = after is not None
        direction = "ASC" if forward else "DESC"
        keys = [key for (key,) in self._rows(
            f"SELECT key FROM entries WHERE file = ? AND kind NOT IN {_HIDDEN} {clause} "
            f"ORDER BY at {direction}, key {direction} LIMIT ?", (*values, limit),
        )]
        return keys if forward else keys[::-1]

    def files_of(self, key: str) -> list[str]:
        """The files that have an entry under this key."""

        return [file for (file,) in self._rows("SELECT file FROM entries WHERE key = ?", (key,))]

    def waiting(self, reader: str, file: str | None, skipped: Mapping[str, Sequence[str]]) -> list[Arrived]:
        """What the reader may not be done with, as it arrived.

        Messages of others that it has not replied to, past its position or
        among the ``skipped`` of a file, and all interruptions of its messages.
        """

        me = endpoint_key(reader)
        return self._arrived(
            f"LEFT JOIN positions p ON p.reader = ? AND p.file = e.file WHERE (? IS NULL OR e.file = ?) AND ("
            f"m.author_key = ? OR e.kind = '{MESSAGE}' AND e.author_key <> ? "
            "AND (e.seq > COALESCE(p.seq, 0) OR (e.file, e.key) IN "
            "(SELECT f.key, k.value FROM json_each(?) f, json_each(f.value) k)) "
            f"AND NOT EXISTS (SELECT 1 FROM entries r WHERE r.file = e.file AND r.target = e.key "
            f"AND r.kind = '{MESSAGE}' AND r.author_key = ?)) ORDER BY e.seq",
            (me, file, file, me, me, json.dumps(skipped), me),
        )

    def given(self, position: str) -> Arrived | None:
        """What a position stands for; None if it was not given out here."""

        seq, _, mark = position.partition(".")
        if not seq.isascii() or not seq.isdigit() or len(seq) > 18:
            return None
        found = self._arrived(f"WHERE e.seq = ? AND e.mark = ? AND {_GIVEN}", (int(seq), mark))
        return found[0] if found else None

    def arrival(self, file: str, id: str) -> Arrived | None:
        """The message or notice of the file with this ID, or None."""

        found = self._arrived(f"WHERE e.file = ? AND e.key = ? AND {_GIVEN}", (file, id))
        return found[0] if found else None

    def _arrived(self, where: str, values: Sequence[object]) -> list[Arrived]:
        return [
            Arrived(file, key, sender, peer, tuple(mentions.split("\n")) if mentions else (), seq,
                    f"{seq}.{mark}", writer or "", n or 0, notice)
            for file, key, sender, peer, mentions, seq, mark, writer, n, notice in self._rows(_ARRIVED + where, values)
        ]

    def reach(self, reader: str, file: str, seq: int) -> int:
        """The latest place this reader is done with once it is done with this one."""

        found = self._rows(
            "SELECT seq FROM positions WHERE reader = ? AND file = ?", (endpoint_key(reader), file))
        return max(seq, *(before for (before,) in found), 0)

    def repeated(self, file: str, writer: str, n: int) -> bool:
        """Whether this writer gave the number to more than one message, after an old backup."""

        return self._rows(
            "SELECT COUNT(*) FROM entries WHERE file = ? AND writer = ? AND n = ?", (file, writer, n))[0][0] > 1

    def uncounted(self, file: str, messages: Iterable[str], handled: Mapping[str, int]) -> list[str]:
        """Those of the given messages that the ``handled`` numbers do not cover for certain."""

        found: list[str] = []
        for key in messages:
            rows = self._rows("SELECT writer, n FROM entries WHERE file = ? AND key = ?", (file, key))
            if not rows or rows[0][1] > handled.get(rows[0][0], 0) or self.repeated(file, *rows[0]):
                found.append(key)
        return found

    def numbers(self, file: str, before: Mapping[str, int], reach: int) -> dict[str, int]:
        """For each writer the last number without a gap, counted on from ``before``, that arrived up to this place."""

        numbers = dict(before)
        writers = self._rows(
            "SELECT DISTINCT writer FROM entries WHERE file = ? AND writer IS NOT NULL AND seq <= ?", (file, reach))
        for (writer,) in writers:
            last = numbers.get(writer, 0)
            for (number,) in self._rows(
                "SELECT n FROM entries WHERE file = ? AND writer = ? AND n > ? AND seq <= ? ORDER BY n",
                (file, writer, last, reach),
            ):
                if number > last + 1:
                    break
                last = number
            if last:
                numbers[writer] = last
        return numbers

    def advance(self, reader: str, seq: int, operation: str, content: str) -> None:
        """Move the reader forward in the file of a given place, never back."""

        with self._transaction() as db:
            db.execute(
                "INSERT INTO positions(reader, file, seq) SELECT ?, file, seq FROM entries WHERE seq = ? "
                "ON CONFLICT(reader, file) DO UPDATE SET seq = MAX(seq, excluded.seq)",
                (endpoint_key(reader), seq),
            )
            self._keep(db, operation, content)

    def keep(self, operation: str, content: str) -> None:
        """Record an operation that moved no position."""

        with self._transaction() as db:
            self._keep(db, operation, content)

    def _keep(self, db: sqlite3.Connection, operation: str, content: str) -> None:
        db.execute("INSERT OR IGNORE INTO operations VALUES (?, ?, NULL)", (operation, content))

    def operation(self, operation: str) -> tuple[str, str | None] | None:
        """What a ``done`` or ``mark`` said and the message it marked, or None."""

        found = self._rows("SELECT content, message FROM operations WHERE id = ?", (operation,))
        return found[0] if found else None

    def close(self) -> None:
        with self._lock:
            self._db.close()
