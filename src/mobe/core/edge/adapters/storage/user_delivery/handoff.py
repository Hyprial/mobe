"""SQLite row transactions for the internal User Cell delivery port."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

_LAYOUT = {
    "owner_progress": ("pair TEXT PRIMARY KEY", "position INTEGER NOT NULL", "pending TEXT"),
    "owner_pairing": ("slot INTEGER PRIMARY KEY", "fingerprint TEXT NOT NULL", "record TEXT NOT NULL"),
    "identity": ("slot INTEGER PRIMARY KEY", "scope TEXT NOT NULL"),
    "receiving_origin": ("slot INTEGER PRIMARY KEY", "policy TEXT NOT NULL", "key_id TEXT NOT NULL", "fingerprint TEXT NOT NULL", "lineage TEXT NOT NULL"),
    "release_origin": ("slot INTEGER PRIMARY KEY", "source TEXT NOT NULL", "successor TEXT NOT NULL",
                       "fingerprint TEXT NOT NULL", "key_id TEXT NOT NULL"),
    "receiver": ("slot INTEGER PRIMARY KEY", "policy TEXT NOT NULL", "successor TEXT"),
    "local_copy": ("slot INTEGER PRIMARY KEY", "policy TEXT NOT NULL", "key_id TEXT NOT NULL"),
    "bootstrap_vote": ("slot INTEGER PRIMARY KEY", "proposal TEXT NOT NULL"),
    "receipts": (
        "operation TEXT PRIMARY KEY",
        "fingerprint TEXT NOT NULL",
        "reply TEXT",
    ),
    "attempts": (
        "operation TEXT PRIMARY KEY",
        "fingerprint TEXT NOT NULL",
        "destination TEXT NOT NULL",
        "reply TEXT",
    ),
}


class _Rows:
    def __init__(self, db, tables):
        self.db = db
        self.tables = tables

    def get(self, table, key):
        key_column, *columns = self.tables[table]
        return self.db.execute(
            f"SELECT {', '.join(columns)} FROM {table} WHERE {key_column}=?", (key,)
        ).fetchone()

    def put(self, table, key, *values):
        columns = self.tables[table]
        placeholders = ", ".join("?" for _ in columns)
        self.db.execute(
            f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
            (key, *values),
        )

    def items(self, table):
        columns = self.tables[table]
        return self.db.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY {columns[0]}"
        ).fetchall()


class SqliteDeliveryRows:
    def __init__(self, path: Path, tables: tuple[str, ...]):
        self.path = path
        self.tables = {t: tuple(decl.split()[0] for decl in _LAYOUT[t]) for t in tables}
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            for table in self.tables:
                db.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(_LAYOUT[table])})"
                )

    @contextmanager
    def transaction(self, *, write=True):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield _Rows(db, self.tables)
