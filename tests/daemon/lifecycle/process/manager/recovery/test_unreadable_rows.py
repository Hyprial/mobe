"""A saved lifecycle operation that cannot be read costs only itself.

The rows are written with SQL, so they can be old or damaged in ways the store never writes. ``undecodable`` holds
bytes that are not UTF-8: SQLite reports it with the class of a locked database. The coordinator and its journal are
real; the domain ports are stand-ins.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.app.correlation.correlation import CorrelationEventRouter
from mobe.core.app.lifecycle.lifecycle_coordinator import LifecycleCoordinator
from mobe.core.app.lifecycle_manager import (
    LifecycleOperation, LifecyclePorts, LifecycleState, _LifecycleStore, _operation_json,
)
from mobe.kernel import StateDatabase
from mobe.kernel.impl.contracts.ports import PortAdmission
from tests.daemon.lifecycle.process.manager.support import (
    TERMINAL_WAIT_SECONDS, _CompletionPorts, _settles, _spec,
)

SECRET = "text-of-the-row"
UNREADABLE = ("smolvm", "not-json", "not-an-object", "missing-field", "unknown-kind", "no-source", "nested", "undecodable")
UNFINISHED = {LifecycleState.RUNNING, LifecycleState.COMPENSATING}


def _request(operation_id: str, name: str) -> dict:
    return json.loads(_operation_json(LifecycleOperation.create(operation_id, _spec(name))))


def _damaged(shape: str, operation_id: str, name: str = "broken") -> str | bytes:
    request = _request(operation_id, name)
    request["note"] = SECRET
    if shape == "smolvm":
        request["target"]["harness"]["executionRuntime"] = {"version": 1, "kind": "smolvm"}
    elif shape == "not-json":
        return "{" + SECRET
    elif shape == "not-an-object":
        return json.dumps([SECRET])
    elif shape == "missing-field":
        del request["target"]["route"]
    elif shape == "unknown-kind":
        request["kind"] = "hibernate"
    elif shape == "no-source":
        request["kind"] = "transfer"
    elif shape == "nested":
        return "[" * 200_000 + "]" * 200_000
    elif shape == "undecodable":
        return b'{"' + SECRET.encode() + b'": "\xff"}'
    return json.dumps(request)


def _write(path: Path, *rows: tuple[str, str | bytes], state: str = "running") -> None:
    _LifecycleStore(StateDatabase(path)).close()
    with closing(sqlite3.connect(path)) as db, db:
        for position, (operation_id, request) in enumerate(rows):
            db.execute(
                "INSERT INTO lifecycle_operations(operation_id, request_digest, request_json, state, error, "
                "error_code, updated_at) VALUES(?, 'digest', CAST(? AS TEXT), ?, NULL, NULL, ?)",
                (operation_id, request, state, float(position)),
            )


def _raw(path: Path, operation_id: str) -> bytes:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT CAST(request_json AS BLOB) FROM lifecycle_operations WHERE operation_id = ?",
                          (operation_id,)).fetchone()[0]


@pytest.fixture
def open_coordinator(tmp_path: Path, actor_host):  # type: ignore[no-untyped-def]
    opened: list[LifecycleCoordinator] = []

    def build(events: list | None = None) -> LifecycleCoordinator:
        router = CorrelationEventRouter()
        ports = _CompletionPorts(router)
        coordinator = LifecycleCoordinator(
            tmp_path / "saga.sqlite3", LifecyclePorts(ports, ports, ports), router, actor_host=actor_host,
            event_sink=None if events is None else lambda event, **fields: events.append((event, fields)),
        )
        opened.append(coordinator)
        return coordinator

    yield build
    for coordinator in opened:
        coordinator.drain(3.0)


def _settled(coordinator: LifecycleCoordinator, *operation_ids: str) -> None:
    _settles(lambda: coordinator.crashed or all(
        coordinator.result(item).state not in UNFINISHED for item in operation_ids))
    assert not coordinator.crashed, coordinator.last_error
    assert {item: coordinator.result(item).state for item in operation_ids if
            coordinator.result(item).state in UNFINISHED} == {}


def _starts_and_stops(coordinator: LifecycleCoordinator, name: str) -> None:
    for operation in (LifecycleOperation.create(f"start-{name}", _spec(name)),
                      LifecycleOperation.deactivate(f"stop-{name}", _spec(name))):
        assert coordinator.submit(operation) is PortAdmission.ACCEPTED
        assert coordinator.wait(operation.operation_id, TERMINAL_WAIT_SECONDS).state is LifecycleState.COMPLETED


@pytest.mark.parametrize("state", ["running", "compensating"])
@pytest.mark.parametrize("shape", UNREADABLE)
def test_only_the_unreadable_row_fails(tmp_path: Path, open_coordinator, shape: str, state: str) -> None:
    path = tmp_path / "saga.sqlite3"
    _write(path, ("before", json.dumps(_request("before", "one"))), ("broken", _damaged(shape, "broken")),
           ("after", json.dumps(_request("after", "two"))), state=state)
    saved = _raw(path, "broken")
    events: list = []
    coordinator = open_coordinator(events)
    _settled(coordinator, "before", "broken", "after")
    broken = coordinator.result("broken")
    assert (broken.state, broken.error_code) == (LifecycleState.FAILED, "LEGACY_OPERATION_UNSUPPORTED")
    assert {coordinator.result(item).state for item in ("before", "after")} == {LifecycleState.COMPENSATED}
    assert _raw(path, "broken") == saved
    (_, line), = events
    assert line["operationId"] == "broken" and line["detail"] == broken.error
    assert SECRET not in line["detail"] and len(line["detail"]) < 400
    _starts_and_stops(coordinator, "broken")
    _starts_and_stops(coordinator, "other")


def test_many_unreadable_rows_all_fail_and_are_logged_once(tmp_path: Path, open_coordinator) -> None:
    rows = [(f"broken-{shape}", _damaged(shape, f"broken-{shape}")) for shape in UNREADABLE]
    _write(tmp_path / "saga.sqlite3", *rows, ("good", json.dumps(_request("good", "one"))))
    ids = [operation_id for operation_id, _ in rows]
    events: list = []
    first = open_coordinator(events)
    _settled(first, *ids, "good")
    assert sorted(line["operationId"] for _, line in events) == sorted(ids)
    assert first.drain(3.0)
    for restart in range(2):
        again = open_coordinator(events)
        _starts_and_stops(again, f"other-{restart}")
        assert {again.result(item).state for item in ids} == {LifecycleState.FAILED}
        assert again.drain(3.0)
    assert len(events) == len(ids)


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), OSError("disk read failed")])
def test_a_storage_error_never_fails_a_good_row(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    _write(tmp_path / "saga.sqlite3", ("good", json.dumps(_request("good", "one"))))
    load, reads = _LifecycleStore.load_reservation, []

    def flaky(store, operation_id):  # type: ignore[no-untyped-def]
        reads.append(operation_id)
        if len(reads) < 3:
            raise error
        return load(store, operation_id)

    monkeypatch.setattr(_LifecycleStore, "load_reservation", flaky)
    events: list = []
    coordinator = open_coordinator(events)
    _settled(coordinator, "good")
    assert coordinator.result("good").state is LifecycleState.COMPENSATED and not events
    assert len(reads) >= 3 and str(error) in coordinator.last_error


def test_an_unexpected_error_on_one_row_is_tried_again(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path / "saga.sqlite3", ("odd", json.dumps(_request("odd", "one"))),
           ("good", json.dumps(_request("good", "two"))))
    load, failing = _LifecycleStore.load_reservation, [True]

    def odd(store, operation_id):  # type: ignore[no-untyped-def]
        if operation_id == "odd" and failing:
            raise RuntimeError("unexpected")
        return load(store, operation_id)

    monkeypatch.setattr(_LifecycleStore, "load_reservation", odd)
    events: list = []
    coordinator = open_coordinator(events)
    _settled(coordinator, "good")
    _starts_and_stops(coordinator, "other")
    assert coordinator._recover_thread.is_alive() and coordinator.result("odd").state in UNFINISHED
    assert _settles(lambda: coordinator.stats()["errors"] >= 3)
    assert len(events) == 1
    failing.clear()
    _settled(coordinator, "odd")
    assert coordinator.result("odd").state is LifecycleState.COMPENSATED
