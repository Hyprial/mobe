"""An automatic restart that is refused three times, with the real application and harness runtime.

The launcher is a stand-in and the runtime's clock is moved by hand, so no case waits for a real pause. The program
runs for more than a minute before it ends: its end is then no failed start, and the three failures are the refusals.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.maintenance import _MaintenanceMixin
from mobe.core.runtime.harness import HarnessFailureNotice
from mobe.core.runtime.harness.runtime.ports import HarnessFailedDrained
from mobe.core.runtime.ports import PreviousProgramRemains
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.identity.agents.registry.entity.support import enable_routines

KEY = "pi:foo"
WAIT = 20.0


class _Member:
    def __init__(self, app, alarms, logged) -> None:  # type: ignore[no-untyped-def]
        self.app, self.alarms, self.logged = app, alarms, logged
        self.now = 1000.0
        self.processes: list[_Process] = []
        self.refused = 0
        self.refuse = False

    def launch(self, _spec):  # type: ignore[no-untyped-def]
        if self.refuse:
            self.refused += 1
            raise PreviousProgramRemains(KEY, 40 + self.refused, "closing")
        self.processes.append(_Process())
        return self.processes[-1]

    def round(self) -> None:
        self.app._harnesses.reconcile()
        _MaintenanceMixin._record_maintenance_outcome(
            self.app, time.monotonic(),
            SimpleNamespace(harness_failed=self.app._harnesses.drain_failure_notices()), (), 0, ())

    def until(self, reached, what: str) -> None:  # type: ignore[no-untyped-def]
        deadline = time.monotonic() + WAIT
        while not reached():
            assert time.monotonic() < deadline, f"{what} never happened"
            self.round()
            time.sleep(0.01)

    def end_program(self) -> None:
        """The program ends after a stable run; the clock then stands still, so nothing restarts yet."""
        self.now += 61
        self.round()
        self.processes[-1].running = False

    def next_try(self) -> None:
        """Let the pause pass and wait until the failed try is settled."""
        before = self.refused
        self.now += 61
        self.until(lambda: self.refused == before + 1 and self.error() == self.reason(), "the next refused try")

    def reason(self) -> str:
        return str(PreviousProgramRemains(KEY, 40 + self.refused, "closing"))

    def error(self) -> object:
        return next((row.get("error") for row in self.app._harnesses.status() if row["id"] == KEY), None)

    def shown(self) -> dict | None:
        row = next((row for row in self.app.handle("agent.list", {})["agents"] if row["actor"] == "foo"), None)
        return None if row is None else row.get("startupFailure")

    def lines(self) -> list[dict]:
        return [fields for event, fields in self.logged if event == "daemon.harness.restart_failed"]


@pytest.fixture
def member(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    alarms: list[str] = []
    logged: list[tuple[str, dict]] = []
    member = _Member(app, alarms, logged)
    enable_routines(app, app.state_dir)
    lifecycle_host(member.launch)
    app._inbox.pending_messages = lambda actor: ()
    monkeypatch.setattr(app._harnesses.actor, "_clock", lambda: member.now)
    monkeypatch.setattr(app, "_raise_harness_failed_alarm", lambda key, **_fields: alarms.append(key))
    write = app._log
    monkeypatch.setattr(app, "_log", lambda level, area, event, **fields: (
        logged.append((event, fields)), write(level, area, event, **fields))[1])
    assert app.handle("agent.start", {"name": "foo", "harness": "pi", "cwd": str(tmp_path)})["running"]
    member.end_program()
    member.refuse = True
    return member


def test_two_refusals_show_the_reason_and_the_third_raises_one_alarm(member) -> None:
    for tries in (1, 2):
        member.next_try()
        member.round()
        assert member.shown()["message"] == member.reason() and member.alarms == []
        assert len(member.lines()) == tries and member.lines()[-1] == {"harness": KEY, "detail": member.reason()}
    member.next_try()
    for _ in range(3):
        member.now += 61
        member.round()
    assert member.refused == 3 and member.alarms == [KEY] and len(member.lines()) == 2
    assert member.shown()["message"] == member.reason()


def _start_again(member) -> None:  # type: ignore[no-untyped-def]
    member.refuse = False
    member.now += 61
    member.until(lambda: len(member.processes) == 2 and member.error() is None, "the start that works")


def _stop(member) -> None:  # type: ignore[no-untyped-def]
    assert member.app.handle("agent.stop", {"name": "foo"})["ok"]


def _delete(member) -> None:  # type: ignore[no-untyped-def]
    preview = member.app.handle("agent.destroy.preview", {"name": "foo"})
    assert member.app.handle("agent.destroy", {"operationId": preview["operationId"]})["ok"]


@pytest.mark.parametrize("settle", [_start_again, _stop, _delete])
def test_a_start_that_works_a_stop_and_a_deletion_each_end_the_reason(member, settle) -> None:
    member.next_try()
    member.round()
    assert member.shown()["message"] == member.reason()
    settle(member)
    assert member.shown() is None
    member.round()
    assert member.shown() is None and member.alarms == []


def test_a_new_agent_with_the_same_name_does_not_show_the_old_reason(member) -> None:
    member.next_try()
    member.round()
    assert set(member.app._refused_restarts) == {KEY}
    _delete(member)
    member.app.agents.create("foo")
    assert member.shown() is None
    assert member.app._refused_restarts == {}


def test_a_try_that_will_be_repeated_is_no_failed_event(member) -> None:
    member.next_try()
    assert member.app._harnesses.drain_failed_events() == ()


def test_only_final_failures_count_as_failed_harnesses() -> None:
    again = HarnessFailureNotice(KEY, error="x", retrying=True)
    assert HarnessFailedDrained("c", 1, 1, (again, HarnessFailureNotice("pi:bar"))).harness_ids == ("pi:bar",)
    assert again.failed_generation is None
    assert not again.matches(HarnessLaunchSpec("pi", "foo", True, status="failed"))
