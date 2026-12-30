'Reconciliation between the desired-state SQLite rows and the document.\n\nStep U0a-1 established the invariant "after the same operation, SQLite\ncontent matches the committed document".  Under U0a-2 (Allen\'s ruling)\nSQLite is the only storage, so the independently-derived side of these\ncomparisons is the committed document itself: the expected rows are built\nHERE, field by field, from ``store.load().to_json()`` -- never through the\nshadow\'s row mapping.  The division of labor with\n``tests/daemon/desired_state/state/sqlite/test_desired_state_sqlite_roundtrip.py``: that file pins the\ndocument-level equivalence (read_document vs the committed serialization,\nplus mutation evidence); this file pins row-level reconciliation (a\nmutated INSERT path lands wrong rows here even when the document round-\ntrips).\n\nS9 layer F3 (2026-12-09) deleted the interactive session and pending\nsession-effect tables: their expected rows, fixtures, and the process\ncolumn migration test are gone.  Dropping the tables from a pre-S9 home is\npinned in ``test_retired_interactive_tables.py``.\n'

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from mobe.core.runtime.agent.desired_state import (
    DesiredState,
    DesiredStateStore,
)

from mobe.kernel import DesiredStateError, HarnessLaunchSpec
from mobe.core.runtime.agent.desired_state.sqlite import DesiredStateSqliteShadow
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
from mobe.kernel import LifecycleMutationRequest

# Must match the canonical encoding used for composite shadow columns; the
# options are restated here on purpose so this file stays independently
# checkable against the JSON document.
_JSON_TEXT = dict(sort_keys=True, separators=(",", ":"))


def _json_text(value: object) -> str:
    return json.dumps(value, **_JSON_TEXT)


_TABLE_KEY: dict[str, tuple[str, ...]] = {
    "model_bindings": ("agent_id", "member_id"),
    "model_binding_operations": ("agent_id", "member_id", "operation_id"),
    "model_agent_lifecycle": ("agent_id",),
    "desired_state_meta": ("key",),
    "root_state": ("id",),
    "harnesses": ("harness", "name", "member"),
    "adapters": ("name",),
    "adapter_model_backup": ("id",),
    "lifecycle_resources": ("domain", "resource_key"),
    "lifecycle_receipts": ("domain", "attempt_token"),
    "deprecated_shared_channels": ("channel",),
    "zenoh_endpoints": ("direction", "ordinal"),
    "service_connections": ("name",),
    "service_connection_origins": ("name",),
    "service_registry": ("id",),
    "service_registry_entries": ("ordinal",),
}


def _read_shadow(db_path: Path) -> dict[str, list[dict[str, Any]]]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        tables = [
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' "
                "AND name != 'harness_restore_settlements'"
            )
        ]
        return {
            table: [
                dict(row)
                for row in connection.execute(f'SELECT * FROM "{table}"')
            ]
            for table in tables
        }
    finally:
        connection.close()


def _expected_tables(state: DesiredState) -> dict[str, list[dict[str, Any]]]:
    """Derive every expected shadow row from the authoritative JSON state."""

    return {
        "model_bindings": [],
        "model_binding_operations": [],
        "model_agent_lifecycle": [],
        "adapters": [],
        "adapter_model_backup": [],
        "desired_state_meta": [
            {"key": "shadow_schema_version", "value": "1"},
        ],
        "root_state": [
            {
                "id": 1,
                "schema_version": state.schema_version,
                "as_mailbox": int(state.as_mailbox),
            }
        ],
        "harnesses": [
            {
                "harness": item.harness,
                "name": item.name,
                "member": item.member,
                "headless": int(item.headless),
                "args_json": _json_text(list(item.args)),
                "ownership": item.ownership,
                "nickname": item.nickname,
                "cwd": item.cwd,
                "endpoint": item.endpoint,
                "session_ref": item.session_ref,
                "command_json": _json_text(list(item.command)),
                "turn_timeout_seconds": item.turn_timeout_seconds,
                "idle_timeout_seconds": item.idle_timeout_seconds,
                "containerized": 0,
                "container_image": None,
                "pinned_owner": item.pinned_owner,
                "model_vendor": item.model_provider,
                "model": item.model,
                # U0b (design ①): the harnesses table gained a status column;
                # the derivation follows the deliberate schema addition.  The
                # assertion's observation method (test-local forward mapping
                # vs the shadow's rows) is unchanged.
                "status": item.status,
                "connector_version": item.connector_version,
                "model_binding_json": _json_text(dict(item.model_binding)) if item.model_binding is not None else None,
            }
            for item in state.harnesses
        ],
        "lifecycle_resources": [
            {
                "domain": item.domain,
                "resource_key": item.resource_key,
                "resource_token": item.resource_token,
                "active": int(item.active),
                "payload_json": _json_text(item.payload),
            }
            for item in state.lifecycle_resources
        ],
        "lifecycle_receipts": [
            {
                "domain": item.domain,
                "attempt_token": item.attempt_token,
                "operation_id": item.operation_id,
                "resource_key": item.resource_key,
                "expected_resource_token": item.expected_resource_token,
                "expected_entity_token": item.expected_entity_token,
                "created_by_operation": int(item.provenance.created_by_operation),
                "changed": int(item.provenance.changed),
                "resource_token": item.provenance.resource_token,
                "retired": int(item.retired),
                "completed": int(item.completed),
                "attempts": item.attempts,
                "correlation_id": item.correlation_id,
                "generation": item.generation,
                "version": item.version,
            }
            for item in state.lifecycle_receipts
        ],
        "deprecated_shared_channels": [
            {"channel": channel} for channel in state.deprecated_shared_channels
        ],
        "zenoh_endpoints": [
            {"direction": direction, "ordinal": ordinal, "endpoint": endpoint}
            for direction, endpoints in (
                ("listen", state.zenoh.listen),
                ("connect", state.zenoh.connect),
            )
            for ordinal, endpoint in enumerate(endpoints)
        ],
        "service_connections": [
            {"name": item.name, "local_port": item.local_port}
            for item in state.service_connections
        ],
        "service_connection_origins": [
            {
                "name": item.name,
                "grant_origin_json": None if item.grant_origin is None else json.dumps(item.grant_origin.to_json()),
            }
            for item in state.service_connections if item.origin_known
        ],
        "service_registry": (
            []
            if state.service_registry is None
            else [
                {
                    "id": 1,
                    "schema_version": state.service_registry.schema_version,
                    "space_id": state.service_registry.space_id,
                    "owner": state.service_registry.owner,
                    "cached_at_ms": state.service_registry.cached_at_ms,
                }
            ]
        ),
        "service_registry_entries": (
            []
            if state.service_registry is None
            else [
                {
                    "ordinal": ordinal,
                    "name": item.name,
                    "device_id": item.device_id,
                    "remote_port": item.remote_port,
                    "protocol": item.protocol,
                    "local_port": item.local_port,
                    "usage": item.usage,
                    "env_json": _json_text(dict(item.env)),
                    "auth": item.auth,
                    "guide": item.guide,
                }
                for ordinal, item in enumerate(state.service_registry.entries)
            ]
        ),
    }


def _assert_reconciled(store: DesiredStateStore, state_dir: Path) -> None:
    shadow = _read_shadow(state_dir / "lifecycle-operations.sqlite3")
    # The committed document, serialized by the store (save validated it
    # through from_json(to_json(...)) first); the row derivation below is
    # test-local and independent of the shadow's row mapping.
    committed = store.load().to_json()
    expected = _expected_tables(DesiredState.from_json(committed))
    assert set(shadow) == set(expected)
    for table, expected_rows in expected.items():
        key = _TABLE_KEY[table]
        actual_rows = sorted(shadow[table], key=lambda row: tuple(
            row[column] for column in key
        ))
        expected_sorted = sorted(expected_rows, key=lambda row: tuple(
            row[column] for column in key
        ))
        assert actual_rows == expected_sorted, (
            f"shadow table {table!r} diverges from the JSON authority"
        )


def _populate(store: DesiredStateStore) -> str:
    """Drive one representative write through every mirrored collection."""

    store.set_mailbox_role(True)
    store.upsert_harness(
        HarnessLaunchSpec(
            harness="codex",
            name="worker-1",
            headless=True,
            args=("--full-auto",),
            nickname="w1",
            cwd="/tmp/w1",
            endpoint="tcp://127.0.0.1:9101",
            session_ref="thread-123",
            command=("/usr/local/bin/codex", "proto"),
            turn_timeout_seconds=90.5,
            idle_timeout_seconds=30.0,
            pinned_owner="owner-1",
            model_provider="openai",
            model="gpt-5.2",
        )
    )
    provenance, _completed = store.apply_harness_lifecycle(
        LifecycleMutationRequest(
            correlation_id="corr-h1",
            attempt_token="attempt-h1",
            operation_id="op-h1",
            expected_resource_token=None,
            payload=EnsureHarnessCommand(
                correlation_id="corr-h1",
                spec=HarnessLaunchProjection(
                    harness="jev",
                    name="relay-1",
                    headless=True,
                    args=("--token", "t"),
                ),
            ),
        ),
        generation=7,
        version=3,
    )
    store.record_harness_lifecycle_failure("attempt-h1", provenance.resource_token)
    store.complete_harness_lifecycle(
        "attempt-h1", provenance.resource_token, generation=9, version=4
    )
    store.update_zenoh_endpoints(
        listen=("tcp://127.0.0.1:9001", "quic://127.0.0.1:9002"),
        connect=("tcp://peer.example:9003",),
    )
    return provenance.resource_token


def test_sqlite_rows_reconcile_after_mutations(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    # Read-only use leaves no store file behind: the database is lazy.
    store.load()
    assert not (tmp_path / "lifecycle-operations.sqlite3").exists()

    _populate(store)

    assert (tmp_path / "lifecycle-operations.sqlite3").exists()
    _assert_reconciled(store, tmp_path)


def test_sqlite_shadow_tracks_updates_and_deletes(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    _populate(store)

    store.remove_harness("codex", "worker-1")
    receipt = store.harness_lifecycle_receipt("attempt-h1")
    assert receipt is not None
    assert store.retire_lifecycle_receipt(
        "harness", "attempt-h1", receipt.provenance.resource_token
    )
    store.confirm_lifecycle_receipt_retired(
        "harness", "attempt-h1", receipt.provenance.resource_token
    )

    _assert_reconciled(store, tmp_path)


def test_transaction_failure_lands_nothing_and_fails_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U0a-2 contract: a failed write lands nothing and fails save().

    Retires ``test_shadow_failure_is_observable_and_never_fails_save``
    (U0a-1).  That test pinned U0a-1's best-effort contract -- a broken
    mirror must not fail save(), the JSON stays authoritative, the lag is
    counted -- and it pinned that contract CORRECTLY; step U0a-2 is exactly
    the step authorized to supersede it.  The superseding design (Allen's
    ruling) went further than the first cut: the JSON projection is gone
    entirely, SQLite is the only storage, and ``shadow_write_failures`` /
    ``last_shadow_error_at`` are retired with the shadow they counted --
    every write failure now raises, so "no failure is silently absorbed"
    is a structural fact, not a counter reading.  The retired counter's
    duty -- surfacing write failures -- moved into ``save()`` raising,
    including the rollback-sentinel write at its two critical moments
    (migration finish, first save onto an empty store).  Do not re-add a
    failure counter for the sentinel: its steady-state write was removed
    on purpose.  The old test's residual
    windows (compensation failure, first-save compensation gap) do not
    exist here: there is no cross-storage window because there is only one
    storage.
    """

    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    _populate(store)
    baseline_tables = _read_shadow(tmp_path / "lifecycle-operations.sqlite3")
    baseline_state = store.load()

    def _broken_insert(self, db, document):  # noqa: ANN001
        raise RuntimeError("injected mid-transaction failure")

    monkeypatch.setattr(DesiredStateSqliteShadow, "_insert_all", _broken_insert)
    with pytest.raises(RuntimeError, match="injected mid-transaction failure"):
        store.set_mailbox_role(False)

    # save() failed -- and nothing landed: the rows are exactly the
    # pre-failure ones (the deletes rolled back with the failed inserts).
    assert (
        _read_shadow(tmp_path / "lifecycle-operations.sqlite3")
        == baseline_tables
    )
    assert store.load() == baseline_state


def test_sqlite_shadow_survives_store_reopen(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    first = DesiredStateStore(path)
    _populate(first)

    # A second store instance (fresh connection onto the same WAL database)
    # must keep the shadow reconciled with the JSON document.
    second = DesiredStateStore(path)
    second.set_mailbox_role(False)
    _assert_reconciled(second, tmp_path)


def test_legacy_execution_runtime_fails_closed_in_json_and_sqlite(tmp_path: Path) -> None:
    """Non-null executionRuntime in JSON or legacy SQLite columns refuses load cleanly."""
    base_doc = DesiredState().to_json()
    base_doc["providers"] = [
        {
            "provider": "codex",
            "name": "worker-1",
            "headless": False,
            "executionRuntime": {"kind": "smolvm"},
        }
    ]
    with pytest.raises(DesiredStateError, match="executionRuntime is unsupported"):
        DesiredState.from_json(base_doc)

    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.upsert_harness(HarnessLaunchSpec(harness="codex", name="worker-1", headless=True))

    db_path = tmp_path / "lifecycle-operations.sqlite3"
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.execute("ALTER TABLE harnesses ADD COLUMN execution_runtime_json TEXT")
            connection.execute(
                "UPDATE harnesses SET execution_runtime_json = ? WHERE name = ?",
                ('{"kind":"smolvm"}', "worker-1"),
            )
    finally:
        connection.close()

    with pytest.raises(DesiredStateError, match="executionRuntime is unsupported"):
        DesiredStateStore(path)


def test_existing_home_keeps_members_and_accepts_next_write(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.set_mailbox_role(True)
    with store.state_db.transaction() as db:
        db.execute("DROP TABLE harnesses")
        db.execute("""
            CREATE TABLE harnesses (
                harness TEXT NOT NULL, name TEXT NOT NULL, member TEXT NOT NULL DEFAULT '',
                headless INTEGER NOT NULL, args_json TEXT NOT NULL, ownership TEXT NOT NULL,
                nickname TEXT, cwd TEXT, endpoint TEXT, session_ref TEXT, command_json TEXT NOT NULL,
                turn_timeout_seconds REAL, idle_timeout_seconds REAL, containerized INTEGER NOT NULL,
                pinned_owner TEXT, container_image TEXT, model_vendor TEXT, model TEXT,
                status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'failed', 'stopped')),
                model_binding_json TEXT, PRIMARY KEY (harness, name, member)
            )
        """)
        db.executemany(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, "
            "command_json, session_ref, status, containerized, container_image) "
            "VALUES('pi', 'desk', ?, ?, '[]', 'managed', '[]', ?, ?, ?, ?)",
            [("editor", 1, "first", "running", 1, "old"), ("reader", 1, "second", "stopped", 0, None),
             ("author", 0, "third", "running", 0, None)],
        )
        db.execute(
            "INSERT INTO lifecycle_receipts(domain, attempt_token, operation_id, resource_key, "
            "created_by_operation, changed, resource_token, retired, completed, attempts) "
            "VALUES('harness','a','op','harness:pi:editor',1,1,'token',0,0,1)"
        )

    reopened = DesiredStateStore(path)
    additional = HarnessLaunchSpec("codex", "new", True)
    reopened.upsert_harness(additional)
    state = DesiredStateStore(path).load()
    expected = (
        HarnessLaunchSpec("pi", "desk", member="editor", status="stopped"),
        HarnessLaunchSpec("pi", "desk", member="reader", status="stopped"),
        HarnessLaunchSpec("pi", "desk", member="author", session_ref="third"),
        additional,
    )
    assert set(state.harnesses) == set(expected)
    assert [receipt.attempt_token for receipt in state.lifecycle_receipts] == ["a"]
    assert reopened.mark_harness_stopped("pi", "desk", "editor") is True
    assert reopened.upsert_harness(HarnessLaunchSpec("pi", "resumed", True)).harnesses
    assert reopened.mark_harness_stopped("pi", "resumed") is True
    with reopened.state_db.read() as db:
        info = list(db.execute("PRAGMA table_info(harnesses)"))
        assert {"containerized", "container_image"} <= {row[1] for row in info}
        assert next(row for row in info if row[1] == "containerized")[3:5] == (1, "0")
        assert db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name='harnesses_legacy_member_migration'"
        ).fetchone() == (0,)


def test_rebuilt_home_keeps_the_published_cli_compatible_schema(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    with store.state_db.transaction() as db:
        db.execute("DROP TABLE harnesses")
        db.execute("""
            CREATE TABLE harnesses (
                harness TEXT NOT NULL, name TEXT NOT NULL, member TEXT NOT NULL DEFAULT '',
                headless INTEGER NOT NULL, args_json TEXT NOT NULL, ownership TEXT NOT NULL,
                nickname TEXT, cwd TEXT, endpoint TEXT, session_ref TEXT, command_json TEXT NOT NULL,
                turn_timeout_seconds REAL, idle_timeout_seconds REAL,
                pinned_owner TEXT, model_vendor TEXT, model TEXT,
                status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'failed', 'stopped')),
                model_binding_json TEXT, PRIMARY KEY (harness, name, member)
            )
        """)
        db.execute(
            "INSERT INTO harnesses(harness,name,member,headless,args_json,ownership,command_json,status) "
            "VALUES('pi','desk','desk',1,'[]','managed','[]','running')"
        )

    reopened = DesiredStateStore(path)
    with reopened.state_db.read() as db:
        assert {"containerized", "container_image"}.issubset(
            {row[1] for row in db.execute("PRAGMA table_info(harnesses)")}
        )
    assert store.mark_harness_stopped("pi", "desk") is True
    with store.state_db.transaction() as db:
        db.execute(
            "INSERT INTO harnesses(harness,name,member,headless,args_json,ownership,command_json,status) "
            "VALUES('pi','resumed','resumed',1,'[]','managed','[]','running')"
        )


@pytest.mark.parametrize("columns", ["", ", containerized INTEGER NOT NULL"])
def test_repairs_the_intermediate_schema_without_losing_a_home(tmp_path: Path, columns: str) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    with store.state_db.transaction() as db:
        original = db.execute("SELECT sql FROM sqlite_master WHERE name='harnesses'").fetchone()[0]
        db.execute("ALTER TABLE harnesses RENAME TO harnesses_retired_columns")
        db.execute(original.replace("containerized INTEGER NOT NULL DEFAULT 0", "containerized INTEGER NOT NULL") if columns else original.replace(", containerized INTEGER NOT NULL DEFAULT 0", "").replace(", container_image TEXT", ""))
        migrated_columns = [
            row[1] for row in db.execute("PRAGMA table_info(harnesses)")
        ]
        names = ", ".join(migrated_columns)
        db.execute(
            f"INSERT INTO harnesses ({names}) SELECT {names} FROM harnesses_retired_columns"
        )
        db.execute("DROP TABLE harnesses_retired_columns")

    reopened = DesiredStateStore(path)
    assert reopened.load().harnesses[0].name == "desk"
    assert reopened.mark_harness_stopped("pi", "desk") is True
    assert reopened.upsert_harness(HarnessLaunchSpec("pi", "resumed", True)).harnesses
    assert reopened.mark_harness_stopped("pi", "resumed") is True


def test_shadow_metadata_does_not_control_the_shared_version(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.set_mailbox_role(True)
    with store.state_db.transaction() as db:
        db.execute("UPDATE desired_state_meta SET value='99' WHERE key='shadow_schema_version'")
        db.execute("PRAGMA user_version=0")

    reopened = DesiredStateStore(path)
    assert reopened.load().as_mailbox is True
    reopened.set_mailbox_role(False)
    with reopened.state_db.read() as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        assert version == 1
        assert db.execute(
            "SELECT value FROM desired_state_meta WHERE key='shadow_schema_version'"
        ).fetchone() == (str(version),)


def test_desired_state_refuses_a_future_database_before_migrating(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    database = tmp_path / "lifecycle-operations.sqlite3"
    db = sqlite3.connect(database)
    try:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA user_version=99")
        before = db.execute("SELECT sql FROM sqlite_master").fetchall()
    finally:
        db.close()

    before_bytes = database.read_bytes()
    with pytest.raises(DesiredStateError, match="schema version 99.*refusing to downgrade"):
        DesiredStateStore(path)
    assert database.read_bytes() == before_bytes
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert db.execute("SELECT sql FROM sqlite_master").fetchall() == before
        assert db.execute("PRAGMA user_version").fetchone() == (99,)


def test_reading_the_restore_fleet_does_not_initialize_or_migrate(tmp_path: Path) -> None:
    assert DesiredStateStore.count_connectors(tmp_path) == 0
    assert list(tmp_path.iterdir()) == []
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    database = store.state_db.path
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert database.name + "-wal" not in before
    assert database.name + "-shm" not in before
    assert DesiredStateStore.count_connectors(tmp_path) == 1
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("mode", ["DELETE", "WAL"])
def test_restore_fleet_refuses_future_database_before_reading_tables(tmp_path: Path, mode: str) -> None:
    database = tmp_path / "lifecycle-operations.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(f"PRAGMA journal_mode={mode}").fetchone() == (mode.lower(),)
        db.execute("PRAGMA user_version=99")
    (tmp_path / "desired-state.json.v1").write_text("not JSON", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    with pytest.raises(DesiredStateError, match="schema version 99.*refusing to downgrade"):
        DesiredStateStore.count_connectors(tmp_path)

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("sqlite_state", ["missing", "no-root", "committed", "committed-empty"])
def test_restore_fleet_reads_only_the_authoritative_document(tmp_path: Path, sqlite_state: str) -> None:
    path = tmp_path / "desired-state.json"
    legacy = DesiredState(harnesses=(HarnessLaunchSpec("pi", "legacy-a", True), HarnessLaunchSpec("pi", "legacy-b", True)))
    path.write_text("retired marker, not a desired-state document", encoding="utf-8")
    if sqlite_state == "no-root":
        with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db:
            db.execute("CREATE TABLE root_state (id INTEGER PRIMARY KEY)")
    elif sqlite_state in {"committed", "committed-empty"}:
        store = DesiredStateStore(path)
        if sqlite_state == "committed":
            store.upsert_harness(HarnessLaunchSpec("pi", "current", True))
        else:
            store.save(DesiredState())
    Path(f"{path}.v1").write_text(json.dumps(legacy.to_json()), encoding="utf-8")
    before = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
    expected = {"missing": 2, "no-root": 2, "committed": 1, "committed-empty": 0}

    assert DesiredStateStore.count_connectors(tmp_path) == expected[sqlite_state]
    assert {file.name: file.read_bytes() for file in tmp_path.iterdir()} == before


def test_restore_fleet_ignores_retired_document_when_no_import_exists(tmp_path: Path) -> None:
    path = tmp_path / "desired-state.json"
    path.write_text("retired marker, not a desired-state document", encoding="utf-8")
    assert DesiredStateStore.count_connectors(tmp_path) == 0
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name != "posix", reason="requires directory mode permissions")
def test_restore_fleet_reads_clean_wal_in_unwritable_directory(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    store = DesiredStateStore(state_dir / "desired-state.json")
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    database = store.state_db.path
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    before = {path.name: path.read_bytes() for path in state_dir.iterdir()}
    assert database.name + "-wal" not in before
    assert database.name + "-shm" not in before

    state_dir.chmod(0o500)
    try:
        if os.access(state_dir, os.W_OK):
            pytest.skip("test process can write through directory permissions")
        assert DesiredStateStore.count_connectors(state_dir) == 1
        assert {path.name: path.read_bytes() for path in state_dir.iterdir()} == before
    finally:
        state_dir.chmod(0o700)


def test_restore_fleet_counts_commits_in_live_wal(tmp_path: Path) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    database = store.state_db.path
    before = database.read_bytes()
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        with db:
            db.execute("DELETE FROM harnesses")
        assert database.read_bytes() == before
        assert DesiredStateStore.count_connectors(tmp_path) == 0


@pytest.mark.parametrize("definition", ["TEXT", "INTEGER NOT NULL DEFAULT 0"])
def test_writable_surplus_column_does_not_rebuild_harnesses(tmp_path: Path, definition: str) -> None:
    path = tmp_path / "desired-state.json"
    store = DesiredStateStore(path)
    store.upsert_harness(HarnessLaunchSpec("pi", "desk", True))
    with store.state_db.transaction() as db:
        db.execute(f"ALTER TABLE harnesses ADD COLUMN extra {definition}")
        db.execute("UPDATE harnesses SET extra = 42")

    reopened = DesiredStateStore(path)
    with reopened.state_db.read() as db:
        assert str(db.execute("SELECT extra FROM harnesses").fetchone()[0]) == "42"
