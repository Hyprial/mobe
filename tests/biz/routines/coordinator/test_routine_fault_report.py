"""A routine that cannot be restored at startup tells its escalation recipient why.

The report uses the routine's own durable alarm queue: a sender that is not
ready yet is retried, and the original error text reaches the reader.  A
report is not awaited; ``pause`` runs behind it in the same queue.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.app.daemon_wiring.routine_service import RoutineServiceAdapter
from tests.biz.routines.teleport.support import OWNER, Clock, make_service, scheduled_yaml, wait_for


def _service(tmp_path: Path, clock: Clock, outcomes: list[str], *, add: bool = True):
    service = make_service(tmp_path, clock=clock)
    calls: list[dict[str, object]] = []

    def escalate(**fields: object) -> object:
        calls.append(dict(fields))
        return SimpleNamespace(status=outcomes.pop(0) if outcomes else "delivered", permanent=False)

    service._alarm = SimpleNamespace(escalate=escalate)
    if add:
        service.add(yaml_text=scheduled_yaml("nightly"), owner="agent:test:machine:keeper")
    return service, calls


def _attempts(tmp_path: Path) -> list[int]:
    [path] = [item for item in (tmp_path / "state").rglob("*.sqlite3") if "routine" in item.name]
    with closing(sqlite3.connect(path)) as db:
        return [row[0] for row in db.execute("SELECT attempts FROM routine_effects")]


def test_the_original_error_reaches_the_escalation_recipient(tmp_path: Path) -> None:
    service, calls = _service(tmp_path, Clock(), [])
    try:
        assert service.report_fault(name="nightly", code="HARNESS_NOT_INSTALLED", detail="codex: not found")
        wait_for(lambda: len(calls) == 1)
        assert calls[0]["to"] == OWNER
        assert str(calls[0]["text"]).endswith("HARNESS_NOT_INSTALLED: codex: not found")
        assert "'nightly' could not be restored" in str(calls[0]["text"])
        assert service.status(name="nightly")["enabled"] is True
    finally:
        service.close()


def test_a_report_that_was_not_delivered_stays_queued(tmp_path: Path) -> None:
    service, calls = _service(tmp_path, Clock(), ["failed"])
    try:
        assert service.report_fault(name="nightly", code="X", detail="first try fails")
        wait_for(lambda: len(calls) == 1)
        wait_for(lambda: _attempts(tmp_path) == [1])
    finally:
        service.close()


def test_an_unknown_routine_reports_nothing(tmp_path: Path) -> None:
    service, calls = _service(tmp_path, Clock(), [])
    try:
        assert service.report_fault(name="gone", code="X", detail="y")
        service.pause(name="nightly")
        assert _attempts(tmp_path) == []
        assert calls == []
    finally:
        service.close()


@pytest.mark.parametrize(("error", "sent", "hidden"), [
    (DaemonRequestError("HARNESS_NOT_INSTALLED", "codex: not found"),
     "HARNESS_NOT_INSTALLED: codex: not found", None),
    (RuntimeError("token=abc /private/path"),
     "RuntimeError: the full error is in the mobe log on this machine", "token=abc"),
])
def test_startup_sends_the_reason_through_the_production_port(
    tmp_path: Path, error: Exception, sent: str, hidden: str | None,
) -> None:
    service, calls = _service(tmp_path, Clock(), [])
    logs: list[tuple[str, dict[str, object]]] = []
    app = object.__new__(DaemonApplication)
    app._routine_service = RoutineServiceAdapter(service)
    app.desired_state = SimpleNamespace(load=lambda: SimpleNamespace(harnesses=(), adapters=()))
    app._log = lambda _level, _component, event, **fields: logs.append((event, fields))

    def ensure(_routine: object, **_: object) -> None:
        raise error

    app._ensure_routine_coordinator_from_specs = ensure
    try:
        app._reconcile_routine_coordinators()
        wait_for(lambda: len(calls) == 1)
        assert str(calls[0]["text"]).endswith(sent)
        assert hidden is None or hidden not in str(calls[0])
        assert [(event, fields["detail"]) for event, fields in logs] == [
            ("routine.coordinator.reconcile_failed", str(error))]
    finally:
        service.close()


def test_restarts_do_not_pile_up_undelivered_reports(tmp_path: Path) -> None:
    clock = Clock()
    service, _calls = _service(tmp_path, clock, ["failed"] * 50)
    try:
        service.report_fault(name="nightly", code="X", detail="first start")
        wait_for(lambda: _attempts(tmp_path) == [1])
    finally:
        service.close()
    service, _calls = _service(tmp_path, clock, ["failed"] * 50, add=False)
    try:
        service.report_fault(name="nightly", code="X", detail="second start")
        service.pause(name="nightly")
        assert len(_attempts(tmp_path)) == 1
    finally:
        service.close()


def test_a_later_start_reports_again_once_the_first_report_arrived(tmp_path: Path) -> None:
    service, calls = _service(tmp_path, Clock(), [])
    try:
        for start in (1, 2):
            service.report_fault(name="nightly", code="X", detail=f"start {start}")
            wait_for(lambda: len(calls) == start and _attempts(tmp_path) == [])
        assert calls[0]["idempotency_key"] != calls[1]["idempotency_key"]
    finally:
        service.close()
