"""SQLite persistence for the PAC routine coordinator journal."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS routine_coordinator_operations (
    operation_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    state TEXT NOT NULL,
    step TEXT NOT NULL,
    receipts_json TEXT NOT NULL,
    result_json TEXT,
    error_code TEXT,
    error_detail TEXT,
    version INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS routine_coordinator_pending
ON routine_coordinator_operations(state,name);
"""

type _LegacyUpdate = tuple[str, str, tuple[str, str] | None]


class SqliteRoutineJournal[Record]:
    def __init__(
        self,
        state_dir: Path,
        *,
        record_factory: Callable[
            [str, str, str, str, str, str, str, str, str | None, str | None, str | None, int],
            Record,
        ],
    ) -> None:
        self.database = Path(state_dir) / "routine-coordinator.sqlite3"
        self._record_factory = record_factory
        self.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Close after each operation so a failed transaction rolls back on close."""
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA busy_timeout=2000")
            db.execute("PRAGMA synchronous=NORMAL")
            yield db

    def load_all(
        self,
        prepare_migration: Callable[[Record], _LegacyUpdate | None] | None = None,
    ) -> tuple[list[Record], Record | None]:
        records: list[Record] = []
        with self._connect() as db:
            rows = db.execute("SELECT * FROM routine_coordinator_operations").fetchall()
            for row in rows:
                record = self._record_factory(*row)
                change = prepare_migration(record) if prepare_migration is not None else None
                if change is not None:
                    updated = self._migrate_legacy(db, row, change)
                    if updated is None:
                        db.rollback()
                        return [], record
                    record = self._record_factory(*updated)
                records.append(record)
            db.commit()
        return records, None

    @staticmethod
    def _migrate_legacy(db: sqlite3.Connection, row: tuple, change: _LegacyUpdate) -> tuple | None:
        operation_id, kind, name, _, _, state, step, receipts, result, error_code, error_detail, version = row
        request_digest, payload_json, remove_step_and_receipts = change
        expected_version = int(version)
        if remove_step_and_receipts is None:
            cursor = db.execute(
                "UPDATE routine_coordinator_operations SET "
                "request_digest=?,payload_json=?,version=version+1 "
                "WHERE operation_id=? AND version=?",
                (request_digest, payload_json, str(operation_id), expected_version),
            )
        else:
            step, receipts = remove_step_and_receipts
            cursor = db.execute(
                "UPDATE routine_coordinator_operations SET "
                "request_digest=?,payload_json=?,step=?,receipts_json=?,version=version+1 "
                "WHERE operation_id=? AND version=?",
                (request_digest, payload_json, step, receipts, str(operation_id), expected_version),
            )
        if cursor.rowcount != 1:
            return None
        return (
            operation_id, kind, name, request_digest, payload_json,
            state, step, receipts, result, error_code, error_detail, expected_version + 1,
        )

    def insert(
        self, *, operation_id: str, kind: str, name: str, request_digest: str,
        payload_json: str, state: str, step: str, receipts_json: str, result_json: str | None,
        error_code: str | None, error_detail: str | None,
    ) -> int:
        with self._connect() as db:
            db.execute(
                "INSERT INTO routine_coordinator_operations VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    operation_id, kind, name, request_digest, payload_json, state, step,
                    receipts_json, result_json, error_code, error_detail,
                ),
            )
            db.commit()
        return 0

    def update(
        self, *, operation_id: str, request_digest: str, expected_version: int,
        state: str, step: str, receipts_json: str, result_json: str | None,
        error_code: str | None, error_detail: str | None,
    ) -> int | None:
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE routine_coordinator_operations SET state=?,step=?,"
                "receipts_json=?,result_json=?,error_code=?,error_detail=?,"
                "version=version+1 WHERE operation_id=? AND request_digest=? "
                "AND version=?",
                (
                    state, step, receipts_json, result_json, error_code, error_detail,
                    operation_id, request_digest, expected_version,
                ),
            )
            if cursor.rowcount != 1:
                db.rollback()
                return None
            db.commit()
        return expected_version + 1
