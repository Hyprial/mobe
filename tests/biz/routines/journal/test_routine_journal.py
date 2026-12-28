"""Exercise the SQLite journal using only temporary homes and independent legacy rows."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import astuple, replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.storage.impl.routine_journal import SqliteRoutineJournal
from mobe.core.runtime.ports.routine_journal import (
    LegacyRoutineJournalUpdate,
    RoutineJournal,
    RoutineJournalRecord,
)

_LEGACY_SCHEMA = """
CREATE TABLE routine_coordinator_operations (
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
CREATE INDEX routine_coordinator_pending ON routine_coordinator_operations(state,name);
"""

_LEGACY_ROWS = (
    (
        "remove-1", "remove", "计划甲", "old-remove", '{ "enforceLast": true }',
        "running", "close_graphs", '{ "routine": { "enabled": true } }',
        '{ "retained": "结果" }', None, "留存明细", 4,
    ),
    (
        "add-1", "add", "计划乙", "old-add",
        '{ "agentCompensation": { "expectedEntityToken": "token" } }',
        "running", "agent_compensate", '{ "originalError": { "code": "LATE" } }',
        None, "LATE", None, 7,
    ),
    (
        "other-1", "add", "计划丙", "other-digest", '{ "owner": "user:test" }',
        "completed", "done", '{ "retained": true }', '{ "retained": true }',
        None, None, 2,
    ),
)

_NEW_RECORD = RoutineJournalRecord(
    operation_id="new-operation", kind="add", name="计划丁", request_digest="new-digest",
    payload_json='{"name":"计划丁","owner":"user:test"}', state="running", step="snapshot",
    receipts_json="{}", result_json=None, error_code=None, error_detail=None, version=0,
)
_REAL_CONNECT = sqlite3.connect


def _journal(state_dir: Path) -> RoutineJournal:
    return SqliteRoutineJournal(state_dir, record_factory=RoutineJournalRecord)


def _insert(journal: RoutineJournal, record: RoutineJournalRecord = _NEW_RECORD) -> int:
    return journal.insert(
        operation_id=record.operation_id, kind=record.kind, name=record.name,
        request_digest=record.request_digest, payload_json=record.payload_json, state=record.state,
        step=record.step, receipts_json=record.receipts_json, result_json=record.result_json,
        error_code=record.error_code, error_detail=record.error_detail,
    )


def _update(
    journal: RoutineJournal, *, operation_id: str = _NEW_RECORD.operation_id,
    request_digest: str = _NEW_RECORD.request_digest, expected_version: int = _NEW_RECORD.version,
    result_json: str = '{"message":"结果"}',
) -> int | None:
    return journal.update(
        operation_id=operation_id, request_digest=request_digest, expected_version=expected_version,
        state="completed", step="done", receipts_json='{"captured":true}',
        result_json=result_json, error_code="STORED", error_detail="明细",
    )


def _rows(database: Path) -> dict[str, tuple]:
    with closing(_REAL_CONNECT(database)) as db:
        return {
            row[0]: row
            for row in db.execute("SELECT * FROM routine_coordinator_operations")
        }


@pytest.fixture
def legacy_db(tmp_path: Path) -> Path:
    database = tmp_path / "routine-coordinator.sqlite3"
    with closing(_REAL_CONNECT(database)) as db, db:
        db.executescript(_LEGACY_SCHEMA)
        db.executemany(
            "INSERT INTO routine_coordinator_operations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            _LEGACY_ROWS,
        )
    return database


def _prepare_migration(record: RoutineJournalRecord) -> LegacyRoutineJournalUpdate | None:
    if record.operation_id == "remove-1":
        return LegacyRoutineJournalUpdate(
            request_digest="upgraded-remove",
            payload_json='{"enforceLast":true,"reservationId":"remove-1"}',
            remove_step_and_receipts=("reserve", '{"legacyRemovalStarted":true}'),
        )
    if record.operation_id == "add-1":
        return LegacyRoutineJournalUpdate(
            request_digest="upgraded-add",
            payload_json='{"agentCompensation":{"settlementId":"supplied-by-caller"}}',
        )
    return None


def test_initialize_uses_legacy_file_schema_and_parent_mode(tmp_path: Path, monkeypatch) -> None:
    state_dir = tmp_path / "state"
    original_mkdir = Path.mkdir
    calls = []

    def mkdir(path, mode=0o777, parents=False, exist_ok=False):
        if path == state_dir:
            calls.append((mode, parents, exist_ok))
        return original_mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    new = _journal(state_dir)
    assert calls == [(0o700, True, True)]
    assert new.load_all() == ([], None)
    with closing(_REAL_CONNECT(state_dir / "routine-coordinator.sqlite3")) as actual:
        with closing(_REAL_CONNECT(":memory:")) as legacy:
            legacy.executescript(_LEGACY_SCHEMA)
            for sql in (
                "PRAGMA table_info(routine_coordinator_operations)",
                "PRAGMA index_list(routine_coordinator_operations)",
                "PRAGMA index_info(routine_coordinator_pending)",
            ):
                assert actual.execute(sql).fetchall() == legacy.execute(sql).fetchall()


def test_load_and_reopen_legacy_database(legacy_db: Path) -> None:
    journal = _journal(legacy_db.parent)
    expected = {row[0]: RoutineJournalRecord(*row) for row in _LEGACY_ROWS}
    records, conflict = journal.load_all()
    assert conflict is None
    assert {record.operation_id: record for record in records} == expected
    reopened, conflict = _journal(legacy_db.parent).load_all()
    assert conflict is None
    assert {record.operation_id: record for record in reopened} == expected
    assert _rows(legacy_db) == {row[0]: row for row in _LEGACY_ROWS}


def test_insert_at_version_zero_never_overwrites_duplicate(tmp_path: Path) -> None:
    journal = _journal(tmp_path)
    assert _insert(journal) == 0
    with pytest.raises(sqlite3.IntegrityError) as raised:
        _insert(journal, replace(_NEW_RECORD, request_digest="different", payload_json="{}"))
    assert raised.value.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY
    assert _journal(tmp_path).load_all() == ([_NEW_RECORD], None)
    assert _rows(tmp_path / "routine-coordinator.sqlite3") == {
        _NEW_RECORD.operation_id: (
            "new-operation", "add", "计划丁", "new-digest", '{"name":"计划丁","owner":"user:test"}',
            "running", "snapshot", "{}", None, None, None, 0,
        ),
    }


@pytest.mark.parametrize(
    "mismatch",
    [
        pytest.param({"operation_id": "unknown"}, id="id"),
        pytest.param({"request_digest": "another-digest"}, id="digest"),
        pytest.param({"expected_version": 1}, id="version"),
    ],
)
def test_update_rejects_mismatched_identity(tmp_path: Path, mismatch) -> None:
    journal = _journal(tmp_path)
    _insert(journal)

    assert _update(journal, **mismatch) is None
    assert _journal(tmp_path).load_all() == ([_NEW_RECORD], None)


def test_two_writers_cannot_overwrite_a_committed_update(tmp_path: Path) -> None:
    first = _journal(tmp_path)
    second = _journal(tmp_path)
    _insert(first)
    first_snapshot, _ = first.load_all()
    second_snapshot, _ = second.load_all()
    assert first_snapshot == second_snapshot == [_NEW_RECORD]

    assert _update(first, expected_version=first_snapshot[0].version) == 1
    assert _update(second, expected_version=second_snapshot[0].version, result_json="{}") is None
    expected = replace(
        _NEW_RECORD, version=1, state="completed", step="done", receipts_json='{"captured":true}',
        result_json='{"message":"结果"}', error_code="STORED", error_detail="明细",
    )
    assert second.load_all() == ([expected], None)
    assert _rows(tmp_path / "routine-coordinator.sqlite3")[_NEW_RECORD.operation_id] == astuple(expected)


def test_legacy_migrations_only_change_designated_columns(legacy_db: Path) -> None:
    with closing(_REAL_CONNECT(legacy_db)) as db, db:
        db.executemany(
            "INSERT INTO routine_coordinator_operations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [(f"peer-{row[0]}", *row[1:]) for row in _LEGACY_ROWS[:2]],
        )
    journal = _journal(legacy_db.parent)
    before = _rows(legacy_db)
    records, conflict = journal.load_all(_prepare_migration)
    assert conflict is None
    remove = replace(
        RoutineJournalRecord(*before["remove-1"]), request_digest="upgraded-remove",
        payload_json='{"enforceLast":true,"reservationId":"remove-1"}', step="reserve",
        receipts_json='{"legacyRemovalStarted":true}', version=5,
    )
    add = replace(
        RoutineJournalRecord(*before["add-1"]), request_digest="upgraded-add",
        payload_json='{"agentCompensation":{"settlementId":"supplied-by-caller"}}', version=8,
    )
    expected = {key: RoutineJournalRecord(*row) for key, row in before.items()}
    expected["remove-1"] = remove
    expected["add-1"] = add
    assert {record.operation_id: record for record in records} == expected
    assert _rows(legacy_db) == {key: astuple(record) for key, record in expected.items()}
    reopened, conflict = _journal(legacy_db.parent).load_all()
    assert conflict is None
    assert {record.operation_id: record for record in reopened} == expected


@pytest.mark.parametrize("failure", ["driver", "conflict", "callback"])
def test_second_legacy_migration_failure_rolls_back_batch(legacy_db: Path, failure: str) -> None:
    before = _rows(legacy_db)
    if failure != "callback":
        action = "RAISE(ABORT, 'second migration failed')" if failure == "driver" else "RAISE(IGNORE)"
        with closing(_REAL_CONNECT(legacy_db)) as db, db:
            db.executescript(f"""
                CREATE TABLE migration_attempts (count INTEGER NOT NULL);
                INSERT INTO migration_attempts VALUES (0);
                CREATE TRIGGER stop_second_migration BEFORE UPDATE ON routine_coordinator_operations
                BEGIN
                    UPDATE migration_attempts SET count=count+1;
                    SELECT {action} WHERE (SELECT count FROM migration_attempts) = 2;
                END;
            """)
    journal = _journal(legacy_db.parent)
    seen = []
    callback_failure = ValueError("second migration callback failed")

    def prepare(record: RoutineJournalRecord) -> LegacyRoutineJournalUpdate | None:
        update = _prepare_migration(record)
        if update is not None:
            seen.append(record.operation_id)
            if failure == "callback" and len(seen) == 2:
                raise callback_failure
        return update

    if failure == "driver":
        with pytest.raises(sqlite3.IntegrityError, match="second migration failed"):
            journal.load_all(prepare)
    elif failure == "callback":
        with pytest.raises(ValueError) as caught:
            journal.load_all(prepare)
        assert caught.value is callback_failure
    else:
        records, conflict = journal.load_all(prepare)
        assert records == []
        assert len(seen) == 2
        assert conflict == RoutineJournalRecord(*before[seen[1]])
    assert set(seen) == {"remove-1", "add-1"}
    assert _rows(legacy_db) == before
    if failure != "callback":
        with closing(_REAL_CONNECT(legacy_db)) as db:
            assert db.execute("SELECT count FROM migration_attempts").fetchone() == (0,)


@pytest.mark.parametrize("operation_id", ["remove-1", "add-1"])
def test_legacy_migration_checks_version_seen_at_load(legacy_db: Path, monkeypatch, operation_id: str) -> None:
    journal = _journal(legacy_db.parent)
    before = _rows(legacy_db)
    update_attempted = False

    class RacingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            nonlocal update_attempted
            if not update_attempted and sql.startswith("UPDATE routine_coordinator_operations"):
                update_attempted = True
                with closing(_REAL_CONNECT(legacy_db)) as rival, rival:
                    rival.execute(
                        "UPDATE routine_coordinator_operations SET version=version+1 WHERE operation_id=?",
                        (operation_id,),
                    )
            return super().execute(sql, parameters)

    def connect(database):
        return _REAL_CONNECT(database, factory=RacingConnection)

    monkeypatch.setattr(sqlite3, "connect", connect)
    old = RoutineJournalRecord(*before[operation_id])
    assert journal.load_all(_prepare_migration) == ([], old)
    assert update_attempted
    before[operation_id] = astuple(replace(old, version=old.version + 1))
    assert _rows(legacy_db) == before


@pytest.fixture
def connections(monkeypatch):
    tracking = SimpleNamespace(opened=[], settings_error=None, commit_error=None)

    class TrackedConnection(sqlite3.Connection):
        executed: list[str]
        commit_attempts: int
        settings: tuple[str, int, int]

        def execute(self, sql, parameters=(), /):
            self.executed.append(sql)
            if tracking.settings_error is not None and sql == "PRAGMA synchronous=NORMAL":
                raise tracking.settings_error
            return super().execute(sql, parameters)

        def commit(self):
            self.commit_attempts += 1
            if tracking.commit_error is not None:
                assert self.in_transaction
                raise tracking.commit_error
            return super().commit()

        def close(self):
            self.settings = (
                super().execute("PRAGMA journal_mode").fetchone()[0],
                super().execute("PRAGMA synchronous").fetchone()[0],
                super().execute("PRAGMA busy_timeout").fetchone()[0],
            )
            super().close()

    def connect(database):
        db = _REAL_CONNECT(database, factory=TrackedConnection)
        db.executed = []
        db.commit_attempts = 0
        tracking.opened.append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", connect)
    return tracking


def _assert_closed(db: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        db.execute("SELECT 1")


def test_connections_apply_policies_and_close(tmp_path: Path, connections) -> None:
    journal = _journal(tmp_path)
    assert journal.load_all() == ([], None)
    assert _insert(journal) == 0
    assert _update(journal) == 1
    init, *runtime = connections.opened
    assert len(runtime) == 3
    assert init.executed == ["PRAGMA journal_mode=WAL", "PRAGMA synchronous=NORMAL"]
    assert init.settings[:2] == ("wal", 1)
    for db in runtime:
        assert db.executed[:2] == ["PRAGMA busy_timeout=2000", "PRAGMA synchronous=NORMAL"]
        assert db.settings == ("wal", 1, 2000)
    for db in connections.opened:
        _assert_closed(db)


@pytest.mark.parametrize("phase", ["initialize", "load", "insert", "update"])
def test_connection_closes_if_configuration_fails(tmp_path: Path, connections, phase: str) -> None:
    if phase == "initialize":
        attempt = partial(_journal, tmp_path)
    else:
        journal = _journal(tmp_path)
        if phase == "load":
            attempt = journal.load_all
        elif phase == "insert":
            attempt = partial(_insert, journal)
        else:
            attempt = partial(_update, journal)
    failure = sqlite3.OperationalError("injected connection configuration failure")
    connections.settings_error = failure

    with pytest.raises(sqlite3.OperationalError) as caught:
        attempt()
    assert caught.value is failure
    failed = connections.opened[-1]
    assert failed.executed[-1] == "PRAGMA synchronous=NORMAL"
    _assert_closed(failed)


@pytest.mark.parametrize("operation", ["load_migrations", "insert", "update"])
def test_failed_commit_propagates_closes_and_does_not_persist(legacy_db: Path, connections, operation: str) -> None:
    journal = _journal(legacy_db.parent)
    if operation == "update":
        _insert(journal)
    before = _rows(legacy_db)
    failure = sqlite3.OperationalError("injected commit failure")
    connections.commit_error = failure

    with pytest.raises(sqlite3.OperationalError) as caught:
        if operation == "load_migrations":
            journal.load_all(_prepare_migration)
        elif operation == "insert":
            _insert(journal)
        else:
            _update(journal)
    assert caught.value is failure
    failed = connections.opened[-1]
    assert failed.commit_attempts == 1
    _assert_closed(failed)
    assert _rows(legacy_db) == before
