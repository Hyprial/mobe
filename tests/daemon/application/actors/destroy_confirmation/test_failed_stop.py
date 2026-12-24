"""Deleting an Agent after an ordinary stop of one of its programs failed (#2258).

The manager, the harness actor, its I/O port and the background cleanup are real.
A daemon restart forgets which Agent such a program belonged to; that is not covered.
"""

from dataclasses import replace
from subprocess import Popen
from threading import Event

import pytest

from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError, ProcessLiveness, ProcessLivenessState
from tests.daemon.application.actors.destroy_confirmation.test_late_stop import (
    UNCONFIRMED,
    _end,
    _LateReal,
    _refusal,
)
from tests.daemon.application.actors.destroy_confirmation.test_slow_start import slow as slow
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.actors.replacement.test_failed_replacement import (
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    rig as rig,
)
from tests.support.agent_destroy import destroy_agent


class _Stuck:
    """One program whose ordinary stop fails until ``release``."""

    def __init__(self, rig, how="agent.stop", member=None):
        self.rig, self.how, self.member = rig, how, member
        rig.managed = how != "member-removal"
        rig.run(replace(rig.spec, member=member))
        self.process = rig.processes[-1]
        rig.stop_failures[id(self.process)] = 1000

    def stop(self):
        with pytest.raises((DomainCommandError, DaemonRequestError)):
            if self.how == "agent.stop":
                self.rig.app.handle("agent.stop", {"name": "worker"})
            else:
                self.rig.client.remove("pi", "worker", self.member)
        assert self.process.running and self.rig.harness.read_harness(f"pi:{self.member or 'worker'}") is None
        return self

    def refused(self):
        assert _refusal(self.rig.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED)
        assert self.process.running and self.rig.sentinel.is_file()

    def ended(self):
        def forgotten():
            self.rig.harness.collect_orphans()
            self.rig.tick(1)
            return not self.rig.client.orphan_status() and not self.rig.harness._late_processes

        wait_until(forgotten, timeout=8)
        assert not self.process.running

    def release(self, how="cleanup"):
        self.rig.stop_failures.clear()
        if how == "own-exit":
            self.process.running = False
        self.ended()


@pytest.mark.parametrize("end", ["own-exit", "cleanup"])
@pytest.mark.parametrize("member", [None, "helper"], ids=["main", "other-name"])
@pytest.mark.parametrize("how", ["agent.stop", "member-removal"])
def test_the_deletion_waits_for_a_program_that_did_not_stop(rig, how, member, end):
    stuck = _Stuck(rig, how, member).stop()
    for _ in range(3):
        stuck.refused()
        rig.tick()
    stuck.release(end)
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.sentinel.exists()


def test_the_deletion_waits_for_a_stop_that_hangs_past_its_deadline(rig, monkeypatch):
    rig.hold_stop = Event()
    stuck = _Stuck(rig)
    rig.stop_failures.clear()
    engine = rig.app._lifecycle_manager._effects_engine
    with monkeypatch.context() as short:
        short.setattr(engine, "_operation_deadline", 0.5)
        short.setattr(engine, "_completion_timeout", 0.05)
        stuck.stop()

    stuck.refused()
    rig.tick()
    stuck.refused()
    rig.hold_stop.set()
    stuck.ended()
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.sentinel.exists()


def test_the_program_of_another_agent_does_not_block_the_deletion(rig):
    rig.app.handle("agent.create", {"name": "other"})
    stuck = _Stuck(rig).stop()
    assert destroy_agent(rig.app, "other")["destroyed"]
    stuck.refused()


def test_a_new_agent_with_the_same_name_is_not_blocked(rig):
    """The name is free only after the old program has ended, so nothing of it is left to block."""

    stuck = _Stuck(rig).stop()
    stuck.refused()
    stuck.release()
    assert destroy_agent(rig.app, "worker")["destroyed"]
    rig.app.handle("agent.create", {"name": "worker"})
    rig.run(rig.spec)
    assert len(rig.running) == 1 and not rig.harness._late_processes
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.running


@pytest.fixture
def pids(rig):
    """Give each double the pid of its own child: the cleanup tells programs apart by pid."""

    launch, children = rig.launch, []

    def launch_with_pid(spec):
        process = launch(spec)
        children.append(Popen(["sleep", "60"]))
        process.pid = children[-1].pid
        return process

    rig.launch = launch_with_pid
    launch_with_pid.children = children
    yield launch_with_pid
    for child in children:
        child.kill()
        child.wait()


def _cleaned_up(rig, stuck):
    rig.stop_failures.clear()

    def forgotten():
        rig.harness.collect_orphans()
        rig.tick(1)
        return not rig.harness._late_processes

    wait_until(forgotten, timeout=8)
    assert not stuck.process.running


def test_a_program_started_next_to_the_stuck_one_does_not_hide_it(rig, pids):
    """The deletion is refused because the old program really still runs."""

    stuck = _Stuck(rig).stop()
    rig.run(rig.spec)
    assert len(rig.running) == 2
    stuck.refused()
    _cleaned_up(rig, stuck)
    assert len(rig.running) == 1
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.running


@pytest.mark.parametrize("end", ["own-exit", "cleanup"])
@pytest.mark.parametrize("how", ["agent.stop", "member-removal"])
def test_a_program_that_never_reports_alive_blocks_the_deletion_too(rig, pids, monkeypatch, how, end):
    """Pi and Agy report UNKNOWN for as long as they run and DEAD only after a stop that worked.

    If one ends by itself after the failed stop, the deletion stays refused until a daemon restart.
    """

    start, stopped = rig.launcher.start, []

    def start_unknown(spec):
        process = start(spec)
        stop = process.stop
        process.stop = lambda: stop() or stopped.append(process)
        process.liveness = lambda: ProcessLiveness(
            ProcessLivenessState.DEAD if process in stopped else ProcessLivenessState.UNKNOWN,
            observed=True, pid=process.pid,
        )
        return process

    monkeypatch.setattr(rig.launcher, "start", start_unknown)
    stuck = _Stuck(rig, how).stop()
    for _ in range(2):
        stuck.refused()
        rig.tick()
    if end == "own-exit":
        stuck.process.running = False
        pids.children[0].kill()
        pids.children[0].wait()
        rig.harness.collect_orphans()
        rig.tick()
        assert _refusal(rig.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED) and rig.sentinel.is_file()
        return
    _cleaned_up(rig, stuck)
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.sentinel.exists()


def test_a_program_that_only_lost_its_connection_blocks_the_deletion(rig, pids, monkeypatch):
    """Before the stop it said "not running" with unknown liveness, but nobody saw its child end."""

    rig.managed = True
    rig.run(rig.spec)
    process, owner, child = rig.processes[0], rig.record.process, pids.children[0]
    process.liveness = lambda: ProcessLiveness(ProcessLivenessState.UNKNOWN, observed=True, pid=process.pid)
    process.running = False
    monkeypatch.setattr(owner, "_observer", None)
    assert not owner.observe_facts().running
    rig.stop_failures[id(process)] = 1000
    with pytest.raises((DomainCommandError, DaemonRequestError)):
        rig.app.handle("agent.stop", {"name": "worker"})
    for _ in range(2):
        assert _refusal(rig.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED)
        assert child.poll() is None and rig.sentinel.is_file()
        rig.harness.collect_orphans()
        rig.tick()
    rig.stop_failures.clear()

    def forgotten():
        rig.harness.collect_orphans()
        rig.tick(1)
        return not rig.harness._late_processes

    wait_until(forgotten, timeout=8)
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.sentinel.exists()


@pytest.fixture(params=["direct", "group"])
def lost(request, slow, monkeypatch):
    """A real process whose client lost its child's connection; the reconcile tick could not stop it.

    Every tick repeats a failed stop, so the I/O port is idle only once the ticks pause.
    """

    orphans, late = slow.harness._io._orphan_processes, object.__new__(_LateReal)
    late.slow, late.harness, late.shape, late.children = slow, slow.harness, request.param, []
    late.stops, late.signals, late.returned, late.collect = 0, 0, Event(), orphans.collect_once
    monkeypatch.setattr(orphans, "collect_once", lambda: 0)
    late.returned.set()
    late.start_process, slow.launch = slow.launch, late.launch
    slow.client.start(slow.spec)
    slow.launch = late.start_process
    slow.launcher.launches[0][2].running = False
    late.real._client.running = False

    def let_go():
        slow.client.reconcile()
        return late.stops >= 1

    try:
        wait_until(let_go, timeout=8)
        wait_until(lambda: not slow.harness._start_stops and slow.harness._io.in_flight == 0, timeout=5)
        assert late.lives() and slow.record.process is None and slow.starts == 1
        yield late
    finally:
        _end(late)


def test_the_deletion_waits_for_a_program_that_reconcile_could_not_stop(slow, lost):
    for _ in range(2):
        assert _refusal(slow.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED)
        assert lost.lives() and slow.sentinel.is_file()
        lost.look()
    lost.deadly = True
    wait_until(lost.settled, timeout=5)
    assert not lost.lives() and not slow.harness._late_processes
    slow.finish()


def test_the_automatic_restart_does_not_wait_for_that_program(slow, lost):
    assert slow.record.restart_after == slow.now + 10.0
    slow.now += 11.0

    def restarted():
        slow.client.reconcile()
        return slow.record.process is not None and slow.record.process.running

    wait_until(restarted, timeout=5)
    assert slow.starts == 2 and lost.lives() and not slow.harness._start_inflight
    assert _refusal(slow.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED)
    assert slow.sentinel.is_file()
    lost.deadly = True
    wait_until(lost.settled, timeout=5)
    slow.finish()


def test_the_deletion_waits_for_a_program_that_a_new_start_could_not_stop(rig, pids, monkeypatch):
    """The replaced process already said "not running", so the start let go of it.

    The tick that forgets it also begins the due restart, and that start rightly
    refuses a deletion until a later tick has settled it.
    """

    old, owner = rig.begin(), rig.record.process
    old.liveness = lambda: ProcessLiveness(ProcessLivenessState.UNKNOWN, observed=True, pid=old.pid)
    old.running = False
    monkeypatch.setattr(owner, "_observer", None)
    assert not owner.observe_facts().running
    rig.stop_failures[id(old)] = 1000
    rig.refuse(rig.new, "previous process did not stop: injected stop failure")
    assert rig.record.process is not owner
    assert _refusal(rig.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED)
    assert pids.children[0].poll() is None and rig.sentinel.is_file()
    rig.stop_failures.clear()

    def forgotten():
        rig.harness.collect_orphans()
        rig.tick(1)
        return not rig.harness._late_processes and not rig.harness._start_inflight

    wait_until(forgotten, timeout=8)
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.sentinel.exists()


def test_a_stop_that_fails_inside_the_deletion_keeps_the_program_known(rig):
    stuck = _Stuck(rig)
    for _ in range(2):
        assert _refusal(rig.app)[1] == UNCONFIRMED
        assert stuck.process.running and rig.sentinel.is_file()
        assert rig.record is not None and not rig.harness._late_processes
    rig.stop_failures.clear()
    assert destroy_agent(rig.app, "worker")["destroyed"]
    assert not rig.running and not rig.sentinel.exists()


def test_a_member_removal_that_fails_during_the_deletion_stops_it(rig, monkeypatch):
    stuck = _Stuck(rig, "member-removal", "helper")
    settle = rig.app._settle_destroy_launches

    def removed_after_the_first_check(agent):
        settle(agent)
        monkeypatch.setattr(rig.app, "_settle_destroy_launches", settle)
        stuck.stop()

    monkeypatch.setattr(rig.app, "_settle_destroy_launches", removed_after_the_first_check)
    stuck.refused()
    stuck.refused()
    stuck.release()
    assert destroy_agent(rig.app, "worker")["destroyed"] and not rig.sentinel.exists()
