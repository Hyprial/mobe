"""A refused automatic restart is logged each time and its reason is in ``agent.list`` at once."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.maintenance import _MaintenanceMixin
from mobe.core.app.application.messaging.status.snapshots import _WorkerSnapshotMixin
from mobe.core.runtime.harness import HarnessFailureNotice
from mobe.core.runtime.ports import PreviousProgramRemains
from mobe.kernel import ipc_errors

KEY = "claude:editor"
REFUSED = str(PreviousProgramRemains(KEY, 41, "closing"))
AGENT = SimpleNamespace(actor="writer", entity_token="now")


@pytest.fixture
def app():  # type: ignore[no-untyped-def]
    logged, alarms = [], []
    snapshot = SimpleNamespace(statuses=(), start_failures={}, desired=None)
    app = SimpleNamespace(
        logged=logged, alarms=alarms, snapshot=snapshot, _log=lambda *event, **fields: logged.append((*event, fields)),
        _raise_harness_failed_alarm=lambda key, **_fields: alarms.append(key),
        _aggregate_readiness_reports=lambda _reports: None, _row_member=lambda _agent: "editor",
        _current_worker_snapshot=lambda: snapshot)

    def report(error: str, *, retrying: bool, **row) -> None:  # type: ignore[no-untyped-def]
        """One maintenance round after the runtime failed to start the program."""
        notice = HarnessFailureNotice(KEY, error=error, retrying=retrying)
        _MaintenanceMixin._record_maintenance_outcome(
            app, time.monotonic(), SimpleNamespace(harness_failed=(notice,)), (), 0, ())
        snapshot.statuses = ({"id": KEY, "name": "writer", "running": False, "error": error, **row},)

    app.report = report
    app.shown = lambda: _WorkerSnapshotMixin._startup_failure_field(app, AGENT)
    return app


def _lines(app) -> list[dict]:  # type: ignore[no-untyped-def]
    return [event[-1] for event in app.logged if event[2] == "daemon.harness.restart_failed"]


def test_each_refusal_is_logged_and_shown_without_an_alarm(app) -> None:
    for tries in (1, 2):
        app.report(REFUSED, retrying=True)
        assert _lines(app) == [{"harness": KEY, "detail": REFUSED}] * tries and app.alarms == []
        failure = app.shown()["startupFailure"]
        assert failure["message"] == REFUSED and failure["code"] == ipc_errors.HARNESS_START_FAILED
        assert set(failure) == {"operationId", "code", "message", "failedAtMs"}


def test_the_last_try_raises_the_alarm_as_before_and_stays_shown(app) -> None:
    app.report(REFUSED, retrying=False)
    assert app.alarms == [KEY] and _lines(app) == []
    assert app.shown()["startupFailure"]["message"] == REFUSED


def test_a_start_that_works_ends_it(app) -> None:
    app.report(REFUSED, retrying=True)
    app.snapshot.statuses = ({"id": KEY, "name": "writer", "running": True},)
    assert app.shown() == {}


def test_a_program_that_ends_later_does_not_bring_the_old_reason_back(app) -> None:
    app.report(REFUSED, retrying=True)
    app.snapshot.statuses = ({"id": KEY, "name": "writer", "running": False, "error": "it ended"},)
    assert app.shown() == {}


def test_other_errors_are_logged_and_not_shown(app) -> None:
    app.report("the program said: value-of-a-setting", retrying=True)
    assert len(_lines(app)) == 1 and app.shown() == {}


@pytest.mark.parametrize("other", [{"name": "reader"}, {"id": "claude:helper"}])
def test_another_agent_or_member_does_not_show_it(app, other) -> None:
    app.report(REFUSED, retrying=True, **other)
    assert app.shown() == {}
