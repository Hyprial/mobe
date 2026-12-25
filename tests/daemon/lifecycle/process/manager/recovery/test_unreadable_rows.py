"""A saved lifecycle operation that cannot be read costs only itself.

The rows are written with SQL, so they can be old or damaged in ways the store never writes. ``undecodable`` holds
bytes that are not UTF-8: SQLite reports it with the class of a locked database. The coordinator and its journal are
real; the domain ports are stand-ins.

``SECRET`` sits where the error of the decoder would quote it: in the kind, in a timeout and in the undecodable text.
Neither the log, nor the saved error, nor ``last_error`` may show it.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.app.correlation.correlation import CorrelationEventRouter
from mobe.core.app.lifecycle import lifecycle_coordinator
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
UNREADABLE = ("smolvm", "not-json", "not-an-object", "missing-field", "unknown-kind", "word-timeout", "huge-timeout",
              "no-source", "nested", "undecodable")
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
        request["kind"] = SECRET
    elif shape == "word-timeout":
        request["target"]["harness"]["turnTimeoutSeconds"] = SECRET
    elif shape == "huge-timeout":
        request["target"]["harness"]["idleTimeoutSeconds"] = 10 ** 400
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
    assert SECRET not in f"{line} {broken.error} {coordinator.last_error}" and len(line["detail"]) < 200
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
    assert len(reads) >= 3 and type(error).__name__ in coordinator.last_error


class _Unprintable(RuntimeError):
    def __str__(self) -> str:
        raise MemoryError


@pytest.mark.parametrize("error", [
    RuntimeError(SECRET), TypeError(SECRET), KeyError(SECRET), AttributeError(SECRET), ValueError(SECRET), MemoryError(),
    _Unprintable(),
], ids=lambda error: type(error).__name__)
def test_an_unexpected_error_while_reading_a_good_row_is_tried_again(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    _write(tmp_path / "saga.sqlite3", ("odd", json.dumps(_request("odd", "one"))),
           ("good", json.dumps(_request("good", "two"))))
    load, failing = _LifecycleStore.load_reservation, [True]

    def odd(store, operation_id):  # type: ignore[no-untyped-def]
        if operation_id == "odd" and failing:
            raise error
        return load(store, operation_id)

    monkeypatch.setattr(_LifecycleStore, "load_reservation", odd)
    events: list = []
    coordinator = open_coordinator(events)
    _settled(coordinator, "good")
    _starts_and_stops(coordinator, "other")
    assert coordinator._recover_thread.is_alive() and coordinator.result("odd").state in UNFINISHED
    assert _settles(lambda: coordinator.stats()["errors"] >= 3)
    assert len(events) == 1 and SECRET not in f"{events} {coordinator.last_error}"
    failing.clear()
    _settled(coordinator, "odd")
    assert coordinator.result("odd").state is LifecycleState.COMPENSATED


@pytest.mark.parametrize("error", [RuntimeError(SECRET), MemoryError()], ids=lambda error: type(error).__name__)
def test_an_unexpected_error_while_planning_holds_back_only_that_row(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    _write(tmp_path / "saga.sqlite3", ("before", json.dumps(_request("before", "one"))),
           ("odd", json.dumps(_request("odd", "two"))), ("after", json.dumps(_request("after", "three"))))
    plan, failing = lifecycle_coordinator._plan, [True]

    def odd(operation):  # type: ignore[no-untyped-def]
        if operation.operation_id == "odd" and failing:
            raise error
        return plan(operation)

    monkeypatch.setattr(lifecycle_coordinator, "_plan", odd)
    events: list = []
    coordinator = open_coordinator(events)
    _settled(coordinator, "before", "after")
    assert {coordinator.result(item).state for item in ("before", "after")} == {LifecycleState.COMPENSATED}
    assert _settles(lambda: coordinator.stats()["errors"] >= 3)
    odd_now = coordinator.result("odd")
    assert odd_now.state in UNFINISHED and odd_now.error_code != "LEGACY_OPERATION_UNSUPPORTED"
    assert len(events) == 1 and SECRET not in f"{events} {coordinator.last_error}"
    failing.clear()
    _settled(coordinator, "odd")
    assert coordinator.result("odd").state is LifecycleState.COMPENSATED


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), RuntimeError(SECRET)],
                         ids=lambda error: type(error).__name__)
def test_a_row_that_cannot_be_marked_does_not_hold_back_the_others(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    _write(tmp_path / "saga.sqlite3", ("before", json.dumps(_request("before", "one"))),
           ("broken", _damaged("not-json", "broken")), ("after", json.dumps(_request("after", "two"))))
    mark, failing = _LifecycleStore.set_state, [True]

    def refuse(store, operation_id, *args, **kwargs):  # type: ignore[no-untyped-def]
        if operation_id == "broken" and failing:
            raise error
        return mark(store, operation_id, *args, **kwargs)

    monkeypatch.setattr(_LifecycleStore, "set_state", refuse)
    events: list = []
    coordinator = open_coordinator(events)
    _settled(coordinator, "before", "after")
    assert coordinator.result("broken").state in UNFINISHED
    assert not [line for _, line in events if line.get("operationId") == "broken"]
    failing.clear()
    _settled(coordinator, "broken")
    assert _settles(lambda: [line for _, line in events if line.get("operationId") == "broken"])
    assert len([line for _, line in events if line.get("operationId") == "broken"]) == 1
    assert SECRET not in f"{events} {coordinator.last_error}"


def test_undecodable_text_in_another_column_never_fails_the_row(tmp_path: Path, open_coordinator) -> None:
    path = tmp_path / "saga.sqlite3"
    _write(path, ("good", json.dumps(_request("good", "one"))))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE lifecycle_operations SET request_digest = CAST(? AS TEXT)", (SECRET.encode() + b"\xff",))
    events: list = []
    coordinator = open_coordinator(events)
    assert _settles(lambda: coordinator.stats()["errors"] >= 3)
    assert coordinator.result("good").state in UNFINISHED and not coordinator.crashed
    assert SECRET not in f"{events} {coordinator.last_error}"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE lifecycle_operations SET request_digest = 'digest'")
    _settled(coordinator, "good")
    assert coordinator.result("good").state is LifecycleState.COMPENSATED


def _held_reader(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event, list[str]]:
    load, reads = _LifecycleStore.load_reservation, []
    started, release = threading.Event(), threading.Event()

    def held(store, operation_id):  # type: ignore[no-untyped-def]
        reads.append(operation_id)
        started.set()
        assert release.wait(10.0)
        return load(store, operation_id)

    monkeypatch.setattr(_LifecycleStore, "load_reservation", held)
    return started, release, reads


def test_closing_ends_a_long_pass_and_marks_nothing(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path / "saga.sqlite3", *((f"broken-{index}", _damaged("not-json", "x")) for index in range(50)))
    started, release, reads = _held_reader(monkeypatch)
    events: list = []
    coordinator = open_coordinator(events)
    assert started.wait(5.0)
    drained: list[bool] = []
    closer = threading.Thread(target=lambda: drained.append(coordinator.drain(5.0)))
    closer.start()
    try:
        assert _settles(lambda: coordinator._closed)
    finally:
        release.set()
        closer.join(10.0)
    assert drained == [True] and len(reads) == 1
    with closing(sqlite3.connect(tmp_path / "saga.sqlite3")) as db:
        states = {LifecycleState(state) for (state,) in db.execute("SELECT state FROM lifecycle_operations")}
    assert states <= UNFINISHED
    assert not events
    again = open_coordinator(events)
    _settled(again, "broken-0")
    assert again.result("broken-0").state is LifecycleState.FAILED


def test_a_waiting_caller_hears_of_the_failed_row(
    tmp_path: Path, open_coordinator, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle_coordinator, "LIFECYCLE_WAIT_STORE_RECHECK_SECONDS", 60.0)
    _write(tmp_path / "saga.sqlite3", ("broken", _damaged("not-json", "broken")))
    started, release, _ = _held_reader(monkeypatch)
    coordinator = open_coordinator([])
    assert started.wait(5.0)
    release_soon = threading.Timer(0.2, release.set)
    release_soon.start()
    asked = time.monotonic()
    try:
        assert coordinator.wait("broken", 30.0).state is LifecycleState.FAILED
        assert time.monotonic() - asked < 3.0
    finally:
        release.set()
        release_soon.join()
