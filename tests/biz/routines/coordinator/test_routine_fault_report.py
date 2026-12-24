"""A routine that cannot be restored at startup tells its escalation recipient why.

The report uses the routine's own durable alarm queue: a sender that is not
ready yet is retried, and the original error text reaches the reader.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from tests.biz.routines.teleport.support import OWNER, Clock, make_service, scheduled_yaml, wait_for


def _service(tmp_path: Path, clock: Clock, outcomes: list[str]):
    service = make_service(tmp_path, clock=clock)
    calls: list[dict[str, object]] = []

    def escalate(**fields: object) -> object:
        calls.append(dict(fields))
        return SimpleNamespace(status=outcomes.pop(0) if outcomes else "delivered", permanent=False)

    service._alarm = SimpleNamespace(escalate=escalate)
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
        assert service.status(name="nightly")["enabled"] is True
        assert calls == []
    finally:
        service.close()
