"""The lifecycle start path's only post-mortem trace.

2026-09-22: a start that was accepted and then never settled raised with no log
line at all -- ``logs/daemon.jsonl`` held nothing for the failing operation, so
neither "how long did it run", "what budget was it given" nor "how often does
this happen" could be answered after the fact, and the failure could not be
dated at all.  These tests pin the events that answer those three questions.

They matter more than usual because the call sites are best-effort by design
(``_log_lifecycle_operation`` swallows a broken sink so it cannot mask the
failure it describes).  That trade is right, but it means a typo'd event name
degrades to silence rather than to a red test -- so the events are asserted
here rather than assumed.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import threading
from typing import Any

import pytest

from mobe.kernel import DaemonRequestError
from mobe.kernel.impl.contracts.ports import PortAdmission
from mobe.core.app.application import DaemonApplication
from mobe.core.runtime.harness.runtime.ports import HarnessLaunchProjection
from mobe.core.app.lifecycle_manager import (
    LifecycleOperation,
    LifecycleResult,
    LifecycleSpec,
    LifecycleState,
)
from mobe.core.edge.adapters.transport.network.route_ports import RouteSpec


from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from mobe.core.app.lifecycle.lifecycle_coordinator import ReservationCompleted
from tests.support.members.launch_digests import launch_digests as launch_digests
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import _start
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path


class _Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, level: str, component: str, event: str, **fields: Any) -> None:
        self.events.append((level, event, fields))

    def named(self, event: str) -> dict[str, Any] | None:
        for _level, name, fields in self.events:
            if name == event:
                return fields
        return None


def _operation() -> LifecycleOperation:
    return LifecycleOperation.create(
        "op-1",
        LifecycleSpec(
            agent_name="worker",
            actor="agent:owner:node-1:worker",
            harness=HarnessLaunchProjection("jev", "worker", True),
            route=RouteSpec("agent:owner:node-1:worker", "live/worker", "inbox/worker"),
        ),
    )


def _app(tmp_path: Path, manager: Any) -> tuple[DaemonApplication, _Recorder]:
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-1",
        owner="owner",
        **_app_injections(),
    )
    app._lifecycle_manager = manager
    recorder = _Recorder()
    app._log = recorder  # type: ignore[method-assign]
    return app, recorder


def _close_app(app: DaemonApplication) -> None:
    # The injected manager is an observation seam, not a lifecycle owner.
    app._lifecycle_manager = None
    try:
        app._close()
    finally:
        app._close_home_lease()


def test_every_operation_records_its_start_and_budget(tmp_path: Path) -> None:
    """The begin half: without it a duration has no denominator."""

    class _Refusing:
        crashed = False

        def submit(self, _operation: LifecycleOperation) -> PortAdmission:
            return PortAdmission.CLOSING

        def wait(self, operation_id: str, _timeout: float) -> LifecycleResult:
            raise AssertionError("a refused operation is never waited on")

    app, recorder = _app(tmp_path, _Refusing())
    try:
        _raises_lifecycle_error(app)
        submitted = recorder.named("daemon.lifecycle.operation.submitted")
        assert submitted is not None, recorder.events
        assert submitted["operationId"] == "op-1"
        assert submitted["kind"] == "create"
        # The declared budget must be on the begin line: the caller's error
        # carries an operation id but no budget, so this is the only place a
        # reader can learn what the operation was allowed to take.
        assert submitted["budgetMs"] == 80000
    finally:
        _close_app(app)


def test_a_refused_admission_says_so_and_how_fast(tmp_path: Path) -> None:
    class _Refusing:
        crashed = False

        def submit(self, _operation: LifecycleOperation) -> PortAdmission:
            return PortAdmission.CLOSING

        def wait(self, operation_id: str, _timeout: float) -> LifecycleResult:
            raise AssertionError("a refused operation is never waited on")

    app, recorder = _app(tmp_path, _Refusing())
    try:
        _raises_lifecycle_error(app)
        refused = recorder.named("daemon.lifecycle.operation.refused")
        assert refused is not None, recorder.events
        assert refused["admission"] == "closing"
        assert isinstance(refused["elapsedMs"], int)
    finally:
        _close_app(app)


def test_the_settle_timeout_is_distinguishable_from_a_refusal(tmp_path: Path) -> None:
    """The 2026-09-22 shape: accepted, then the deadline expired."""

    class _Slow:
        crashed = False

        def submit(self, _operation: LifecycleOperation) -> PortAdmission:
            return PortAdmission.ACCEPTED

        def wait(self, operation_id: str, _timeout: float) -> LifecycleResult:
            raise TimeoutError(f"lifecycle operation still running: {operation_id}")

    app, recorder = _app(tmp_path, _Slow())
    try:
        _raises_lifecycle_error(app)
        unsettled = recorder.named("daemon.lifecycle.operation.unsettled")
        assert unsettled is not None, recorder.events
        assert unsettled["operationId"] == "op-1"
        assert unsettled["budgetMs"] == 80000
        assert isinstance(unsettled["elapsedMs"], int)
    finally:
        _close_app(app)


def test_a_terminal_failure_records_the_state_and_the_code(tmp_path: Path) -> None:
    class _Failing:
        crashed = False

        def submit(self, _operation: LifecycleOperation) -> PortAdmission:
            return PortAdmission.ACCEPTED

        def wait(self, operation_id: str, _timeout: float) -> LifecycleResult:
            return LifecycleResult(
                operation_id=operation_id,
                state=LifecycleState.FAILED,
                completed_effects=(),
                compensated_effects=(),
                error="boom",
                error_code="SOMETHING_FAILED",
            )

    app, recorder = _app(tmp_path, _Failing())
    try:
        _raises_lifecycle_error(app)
        failed = recorder.named("daemon.lifecycle.operation.failed")
        assert failed is not None, recorder.events
        assert failed["state"] == "failed"
        assert failed["errorCode"] == "SOMETHING_FAILED"
    finally:
        _close_app(app)


def test_a_settled_operation_records_how_long_it_took(tmp_path: Path) -> None:
    """The reading that separates "stuck" from "close to the budget"."""

    class _Completing:
        crashed = False

        def submit(self, _operation: LifecycleOperation) -> PortAdmission:
            return PortAdmission.ACCEPTED

        def wait(self, operation_id: str, _timeout: float) -> LifecycleResult:
            return LifecycleResult(
                operation_id=operation_id,
                state=LifecycleState.COMPLETED,
                completed_effects=(),
                compensated_effects=(),
            )

    app, recorder = _app(tmp_path, _Completing())
    try:
        app._ensure_agent = lambda *a, **k: None  # type: ignore[method-assign]
        app._run_lifecycle_operation(_operation())
        settled = recorder.named("daemon.lifecycle.operation.settled")
        assert settled is not None, recorder.events
        assert settled["operationId"] == "op-1"
        assert isinstance(settled["elapsedMs"], int)
    finally:
        _close_app(app)


def test_unknown_reservation_logs_writer_waiting_for_lock(real_rig, monkeypatch):
    app, launcher = real_rig
    recorder = _Recorder()
    monkeypatch.setattr(app, "_log", recorder)
    store = app._state_persistence._journal_store
    db = store._state_db
    reserve = store.reserve
    before_write = threading.Event()
    proceed = threading.Event()

    def reserve_with_barrier(operation):
        before_write.set()
        assert proceed.wait(10)
        return reserve(operation)

    monkeypatch.setattr(store, "reserve", reserve_with_barrier)
    with ThreadPoolExecutor(max_workers=1) as caller:
        started = caller.submit(_start, app)
        try:
            assert before_write.wait(10)
            with db._write_lock:
                proceed.set()
                with pytest.raises(DaemonRequestError) as failure:
                    started.result(timeout=10)
                assert launcher.launches == []
        finally:
            proceed.set()

    event = recorder.named("daemon.lifecycle.reservation.outcome_unknown")
    assert event is not None
    assert failure.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert failure.value.data == {"operationId": event["operationId"]}
    assert event["reservationLookup"] == "row_missing"
    assert event["reservationBudgetMs"] == 2000
    assert event["reservationStage"] == "writeLockWait"
    timings = event["reservationTimingsMs"]
    assert {"admission", "workerPickup", "writerPickup", "writeLockWait"} <= timings.keys()
    assert timings["writeLockWait"] > 0
    assert "commit" not in timings


@pytest.mark.parametrize("lookup_fails", [True, False], ids=["lookup-error", "readable"])
def test_late_reservation_reply_logs_only_a_failed_lookup(real_rig, monkeypatch, lookup_fails):
    app, launcher = real_rig
    recorder = _Recorder()
    monkeypatch.setattr(app, "_log", recorder)
    manager = app._lifecycle_manager
    journal = manager._store
    deliver = manager._deliver
    load = journal.load_reservation
    reply_parked = threading.Event()
    release = threading.Event()
    caller = threading.current_thread()
    target_id = None

    def deliver_after_lookup(completion):
        nonlocal target_id
        if isinstance(completion, ReservationCompleted) and completion.operation.operation_id.startswith("lifecycle-start:"):
            target_id = completion.operation.operation_id
            reply_parked.set()
            assert release.wait(10)
        return deliver(completion)

    secret = "private message /some/private/home"

    def load_then_release(operation_id):
        if threading.current_thread() is not caller or not operation_id.startswith("lifecycle-start:"):
            return load(operation_id)
        try:
            assert reply_parked.is_set() and operation_id == target_id
            row = load(operation_id)
            if lookup_fails:
                error = sqlite3.OperationalError(secret)
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise error
            return row
        finally:
            release.set()

    monkeypatch.setattr(manager, "_deliver", deliver_after_lookup)
    monkeypatch.setattr(journal, "load_reservation", load_then_release)
    try:
        if lookup_fails:
            with pytest.raises(DaemonRequestError) as failure:
                _start(app)
            assert failure.value.code == "SUBMIT_OUTCOME_UNKNOWN"
            assert failure.value.data == {"operationId": target_id}
            assert secret not in str(failure.value)
            event = recorder.named("daemon.lifecycle.reservation.outcome_unknown")
            assert event is not None
            assert event["reservationLookup"] == "lookup_failed"
            assert event["reservationLookupErrorType"] == "OperationalError"
            assert event["reservationLookupSqliteCode"] == sqlite3.SQLITE_BUSY
            assert event["reservationBudgetMs"] == 2000
            assert event["reservationStage"] == "reply"
            timings = event["reservationTimingsMs"]
            assert {"admission", "writerPickup", "writeLockWait", "begin", "commit", "reply"} <= timings.keys()
            assert secret not in str(event)
        else:
            _start(app)
            assert recorder.named("daemon.lifecycle.reservation.outcome_unknown") is None
            assert len(launcher.launches) == 1
    finally:
        release.set()
    assert reply_parked.is_set() and target_id is not None


def _raises_lifecycle_error(app: DaemonApplication) -> None:
    """Drive one failing call; the code it raises is pinned elsewhere."""

    with pytest.raises(Exception):
        app._run_lifecycle_operation(_operation())
