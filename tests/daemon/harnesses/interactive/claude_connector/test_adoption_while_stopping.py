"""What a stopping daemon does with a terminal whose start returns too late (#2580).

A program that the actor already owns is kept for the next daemon
(``test_shutdown_custody.py``).  Here the takeover or the launch has not
returned yet when the daemon begins to stop, or when the actor is told so, which
is later.  The saved row decides: the terminal is kept if the next daemon can
take it over, and stopped otherwise.
The connector, the launcher and the actor are real; only the terminal host is a
double.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import ProcessOwner, own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    HarnessStartTimerElapsedCommand,
    RemoveHarnessCommand,
    RestoreHarnessesCommand,
    StopHarnessesCommand,
)
from mobe.kernel import LifecycleMutationCompleted, PortCommandRejected
from tests.daemon.harnesses.actors.authority.support import _wait_for
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.daemon.lifecycle.lifecycle.ports.support import _request

_WAIT = 20.0
_KEY = "claude:editor"


class _Stopping:
    """A daemon whose terminal host answers ``held`` only when it is released."""

    def __init__(self, rig, monkeypatch, held: str) -> None:
        self.entered, self.release, self.begun, self.told = (threading.Event() for _ in range(4))
        self.events: list[object] = []
        self.closed = False
        host_call = getattr(rig.host, held)

        def answer_when_released(*args, **kwargs):
            self.entered.set()
            assert self.release.wait(_WAIT)
            return host_call(*args, **kwargs)

        monkeypatch.setattr(rig.host, held, answer_when_released)
        self.connector, launcher = rig.boot()
        self.actor = HarnessRuntimeActor(
            launcher,
            event_sink=self.events.append,
            desired_state=rig.desired,
            desired_state_io_factory=DesiredStateIoPort,
            actor_host_fallback=standalone_actor_host_registry,
            orphan_processes_factory=OrphanProcessAuthority,
            process_owner_factory=own_process,
            stopping=self.begun.is_set,
        )
        handle = self.actor._on_stop_all

        def handled(command):
            handle(command)
            self.told.set()

        monkeypatch.setattr(self.actor, "_on_stop_all", handled)

    def begin(self, command) -> None:
        self.actor.submit(command)
        assert self.entered.wait(_WAIT)

    def remove(self, *, keeps_row: bool = False) -> None:
        """Stop the Agent as a user does, and wait until that is done."""

        command = RemoveHarnessCommand("remove", "claude", "worker", member="editor", keep_intent=keeps_row)
        self.actor.submit(_request("remove", 0, command))
        _wait_for(lambda: any(isinstance(item, LifecycleMutationCompleted) for item in self.events), _WAIT)

    def begin_to_stop_and_time_out(self) -> None:
        """The daemon begins to stop; then the start is given up, not yet returned."""

        self.begun.set()
        record = self.actor._records[_KEY]
        self.actor.submit(
            HarnessStartTimerElapsedCommand(record.attempt_correlation_id, record.generation, 0, _KEY)
        )
        _wait_for(lambda: not record.starting, _WAIT)

    def let_the_host_answer(self) -> None:
        self.release.set()
        _wait_for(lambda: self.actor._io.in_flight == 0, _WAIT)

    def stop(self) -> None:
        """Tell the actor to stop, and only then let the terminal host answer."""

        self.begun.set()
        self.actor.submit(StopHarnessesCommand("stop", int((time.monotonic() + _WAIT) * 1000)))
        assert self.told.wait(_WAIT)
        self.let_the_host_answer()

    def close(self) -> None:
        self.release.set()
        if not self.closed:
            self.closed = True
            assert self.actor.close_runtime(_WAIT)
            self.connector.close()


@pytest.fixture
def stopping(rig, monkeypatch):
    daemons: list[_Stopping] = []

    def begin(held: str) -> _Stopping:
        daemons.append(_Stopping(rig, monkeypatch, held))
        return daemons[-1]

    yield begin
    for daemon in daemons:
        daemon.close()


def _saved(rig):
    spec = replace(rig.spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    return spec


def _live_terminal(rig):
    """A saved Agent whose terminal outlived the daemon before this one."""

    spec = _saved(rig)
    previous, launcher = rig.boot()
    launcher.start(spec)
    previous.close()
    assert len(rig.host.rows) == 1
    return spec


def _taken_over_by_the_next_daemon(rig, spec) -> bool:
    live = rig.host.rows
    _, launcher = rig.boot()
    launcher.start(spec)
    return len(live) == 1 and rig.host.rows == live and len(rig.host.launches) == 1


@pytest.mark.parametrize("returns", ["before-the-stop", "during-the-stop"])
def test_a_live_terminal_outlives_a_stop_during_its_takeover(rig, stopping, returns):
    spec = _live_terminal(rig)
    daemon = stopping("observe_existing_member")

    daemon.begin(RestoreHarnessesCommand("restore", (spec,)))
    if returns == "before-the-stop":
        daemon.release.set()
        _wait_for(lambda: any(row.running for row in daemon.actor.read_harnesses()), _WAIT)
    daemon.stop()
    daemon.close()

    assert rig.host.removed == []
    assert [(row.status, row.session_ref) for row in rig.desired.load().harnesses] == [("running", spec.session_ref)]
    assert _taken_over_by_the_next_daemon(rig, spec)


def test_a_restored_terminal_that_opens_during_the_stop_is_kept(rig, stopping):
    spec = _saved(rig)
    daemon = stopping("ensure_running_and_run_terminal")

    daemon.begin(RestoreHarnessesCommand("restore", (spec,)))
    daemon.stop()
    daemon.close()

    assert rig.host.removed == []
    assert _taken_over_by_the_next_daemon(rig, spec)


def test_a_first_start_that_opens_during_the_stop_is_undone(rig, stopping):
    """No row names this terminal yet, so the next daemon could not find it."""

    rig.desired.remove_harness("claude", "worker", "editor")
    launch = HarnessLaunchProjection(
        "claude", "worker", False, member="editor", cwd=rig.spec.cwd, command=rig.spec.command
    )
    daemon = stopping("ensure_running_and_run_terminal")

    daemon.begin(_request("first", 0, EnsureHarnessCommand("first", launch)))
    daemon.stop()

    assert len(rig.host.launches) == len(rig.host.removed) == 1
    assert rig.host.rows == ()


@pytest.mark.parametrize("keeps_row", [False, True], ids=["stopped-or-deleted", "stopped-to-restart"])
def test_a_terminal_that_somebody_stopped_does_not_outlive_the_daemon(rig, stopping, keeps_row):
    spec = _live_terminal(rig)
    live = rig.host.rows
    daemon = stopping("observe_existing_member")

    daemon.begin(RestoreHarnessesCommand("restore", (spec,)))
    daemon.remove(keeps_row=keeps_row)
    assert bool(rig.desired.load().harnesses) is keeps_row
    daemon.stop()

    assert tuple(rig.host.removed) == live
    assert rig.host.rows == ()


def test_a_takeover_that_timed_out_before_the_actor_is_told_is_kept(rig, stopping):
    spec = _live_terminal(rig)
    daemon = stopping("observe_existing_member")

    daemon.begin(RestoreHarnessesCommand("restore", (spec,)))
    daemon.begin_to_stop_and_time_out()
    daemon.let_the_host_answer()
    assert rig.host.removed == []
    daemon.stop()
    daemon.close()

    assert rig.host.removed == []
    assert [(row.status, row.session_ref) for row in rig.desired.load().harnesses] == [("running", spec.session_ref)]
    assert _taken_over_by_the_next_daemon(rig, spec)


@pytest.mark.parametrize("removed", ["before-it-returns", "after-it-returns"])
def test_a_takeover_that_timed_out_can_still_be_stopped_by_somebody(rig, stopping, removed):
    spec = _live_terminal(rig)
    live = rig.host.rows
    daemon = stopping("observe_existing_member")

    daemon.begin(RestoreHarnessesCommand("restore", (spec,)))
    daemon.begin_to_stop_and_time_out()
    if removed == "before-it-returns":
        daemon.remove()
        daemon.let_the_host_answer()
    else:
        daemon.let_the_host_answer()
        assert rig.host.removed == []
        daemon.remove()
    _wait_for(lambda: rig.host.removed, _WAIT)
    daemon.stop()

    assert tuple(rig.host.removed) == live
    assert rig.host.rows == ()


@pytest.mark.parametrize("command", ["restore", "ensure"])
def test_an_agent_that_runs_again_after_a_stop_is_kept(rig, stopping, command):
    """The stop concerned the earlier run; it must not end the terminal of this one."""

    spec = _live_terminal(rig)
    daemon = stopping("observe_existing_member")
    daemon.remove()
    assert rig.desired.load().harnesses == ()
    rig.desired.upsert_harness(spec)
    launch = HarnessLaunchProjection(
        "claude", "worker", False, member="editor", cwd=spec.cwd, command=spec.command, session_ref=spec.session_ref
    )

    daemon.begin(
        RestoreHarnessesCommand("restore", (spec,))
        if command == "restore"
        else EnsureHarnessCommand("ensure", launch)
    )
    daemon.stop()
    daemon.close()

    assert rig.host.removed == []
    assert _taken_over_by_the_next_daemon(rig, spec)


def test_a_stop_that_could_not_be_saved_does_not_end_the_terminal(rig, stopping, monkeypatch):
    spec = _live_terminal(rig)
    daemon = stopping("observe_existing_member")

    def disk_error(*_args, **_kwargs):
        raise OSError("the disk is full")

    daemon.begin(RestoreHarnessesCommand("restore", (spec,)))
    with monkeypatch.context() as broken:
        broken.setattr(rig.desired, "apply_harness_lifecycle", disk_error)
        daemon.actor.submit(
            _request("remove", 0, RemoveHarnessCommand("remove", "claude", "worker", member="editor"))
        )
        _wait_for(lambda: any(isinstance(item, PortCommandRejected) for item in daemon.events), _WAIT)
    daemon.stop()
    daemon.close()

    assert rig.host.removed == []
    assert _taken_over_by_the_next_daemon(rig, spec)


def test_a_terminal_that_names_no_session_is_not_kept(rig, stopping, monkeypatch):
    """The row names none either; that does not make it the terminal of this row."""

    monkeypatch.setattr(ProcessOwner, "session_ref", None)
    daemon = stopping("ensure_running_and_run_terminal")

    daemon.begin(RestoreHarnessesCommand("restore", (rig.spec,)))
    assert [row.session_ref for row in rig.desired.load().harnesses] == [None]
    daemon.stop()

    assert len(rig.host.launches) == len(rig.host.removed) == 1
    assert rig.host.rows == ()
