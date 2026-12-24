"""Known-space rows in the shared content ledger."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


_CREATE_TABLE = "CREATE TABLE IF NOT EXISTS known_spaces (spaceId TEXT PRIMARY KEY NOT NULL)"


@contextmanager
def immediate_ledger_transaction(db: sqlite3.Connection):
    """Reserve the writer through unlink without waiting for another connection."""
    timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.execute("PRAGMA busy_timeout=0")
    try:
        db.execute("BEGIN IMMEDIATE")
        with db:
            yield
    finally:
        db.execute(f"PRAGMA busy_timeout={timeout}")


def register_known_spaces(db: sqlite3.Connection, space_ids: frozenset[str]) -> None:
    db.execute(
        "PRAGMA synchronous=FULL; -- durability: FULL -- Persist space inventory before permitting reclaim."
    )
    try:
        with immediate_ledger_transaction(db):
            db.execute(_CREATE_TABLE)
            db.executemany("INSERT OR IGNORE INTO known_spaces(spaceId) VALUES (?)", ((sid,) for sid in space_ids))
    finally:
        db.execute("PRAGMA synchronous=NORMAL")


def retire_known_space(db: sqlite3.Connection, space_id: str) -> int:
    """Forget a removed space inside the caller's transaction; return the new reclaim candidates."""
    queued = db.execute("INSERT OR IGNORE INTO blob_reclaims SELECT DISTINCT sha FROM blob_refs WHERE spaceId = ?", (space_id,))
    db.execute("DELETE FROM blob_refs WHERE spaceId = ?", (space_id,))
    db.execute(_CREATE_TABLE)
    db.execute("DELETE FROM known_spaces WHERE spaceId = ?", (space_id,))
    return queued.rowcount


def read_known_spaces(path: Path, timeout: float) -> frozenset[str] | None:
    """Return a complete committed ID snapshot, or None when it cannot be read."""
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=timeout)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'known_spaces'").fetchone() is None:
                return frozenset()
            return frozenset(row[0] for row in db.execute("SELECT spaceId FROM known_spaces"))
    except sqlite3.Error:
        return None


def known_spaces_are_open(db: sqlite3.Connection, opened: frozenset[str]) -> bool:
    return all(space_id in opened for (space_id,) in db.execute("SELECT spaceId FROM known_spaces"))
