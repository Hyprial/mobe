"""A start that replaces a running process keeps that process until it has ended (#2279, #2267).

The manager, the harness actor, its I/O port and process custody are real.  Only
the launcher and the processes are doubles; each process answers ALIVE or DEAD,
because custody never collects a process without that answer.
"""

from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest

from mobe.core.app.composition.views import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.runtime.ports import HarnessDelivery, HarnessResult
from mobe.error.domain import DomainCommandError
from mobe.kernel import (
    DaemonRequestError,
    HarnessLaunchSpec,
    ProcessLiveness,
    ProcessLivenessState,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.actors.authority.support import _AgentIdentity, _envelope
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from tests.support.agent_destroy import destroy_agent

KEY = "pi:worker"


class _Replacement:
    def __init__(self, app, launcher, monkeypatch):
        self.app, self.launcher, self.monkeypatch = app, launcher, monkeypatch
        self.client, self.harness = app._harnesses, app._harnesses.actor
        self.stop_failures: dict[int, int] = {}
        self.stops: list[object] = []
        self.launch_error, self.hold_launch, self.hold_stop = None, None, None
        self.launching, self.stopping = Event(), Event()
        self.launch = launcher.start
        monkeypatch.setattr(launcher, "start", self.start)
        monkeypatch.setattr(self.harness, "_restart_backoff_seconds", 0.0)
        monkeypatch.setattr(self.harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
        app.handle("agent.create", {"name": "worker"})
        self.sentinel = Path(app.agents.resolve_workspace_path("worker")) / "retained"
        self.sentinel.touch()
        self.spec = HarnessLaunchSpec("pi", "worker", True, cwd=app.test_workspace)
        self.new = replace(self.spec, model="other")

    def start(self, spec):
        if self.processes and self.hold_launch is not None:
            self.launching.set()
            assert self.hold_launch.wait(20)
        if self.processes and self.launch_error is not None:
            raise self.launch_error
        process = self.launch(spec)
        stop, first = process.stop, len(self.processes) == 1

        def stop_process():
            self.stops.append(process)
            if first and self.hold_stop is not None:
                self.stopping.set()
                assert self.hold_stop.wait(20)
            if self.stop_failures.get(id(process), 0):
                self.stop_failures[id(process)] -= 1
                raise OSError("injected stop failure")
            stop()

        process.stop = stop_process
        process.turns, process.results = [], []
        process.enqueue = lambda delivery: process.turns.append(delivery.delivery_id) or True
        process.drain_results = lambda limit=None: tuple(process.results.pop() for _ in process.results[:])
        process.interrupt = lambda delivery_id, *, timeout=1.0: False
        process.liveness = lambda: ProcessLiveness(
            ProcessLivenessState.ALIVE if process.running else ProcessLivenessState.DEAD, observed=True,
        )
        return process

    @property
    def processes(self):
        return [process for _, _, process in self.launcher.launches]

    @property
    def specs(self):
        return [spec for spec, _, _ in self.launcher.launches]

    @property
    def running(self):
        return [process for process in self.processes if process.running]

    @property
    def record(self):
        return self.harness._records.get(KEY)

    @property
    def row(self):
        return next((row for row in self.client.status() if row["id"] == KEY), None)

    def begin(self, *, managed=False):
        """Start the process that every test then tries to replace."""

        self.managed = managed
        self.run(self.spec)
        self.old, self.owned = self.processes[0], self.record.process
        self.generations = self.client.streaming_generations()
        assert self.generations == {"worker": 1}
        return self.old

    def run(self, spec):
        if self.managed:
            self.count = getattr(self, "count", 0) + 1
            operation = LifecycleOperation.create(f"start-{self.count}", self.app._lifecycle_spec(spec))
            self.app._run_lifecycle_operation(operation)
        else:
            self.client.start(spec)

    def refuse(self, spec, match):
        with pytest.raises((DomainCommandError, DaemonRequestError), match=match) as failure:
            self.run(spec)
        return failure.value

    def owns_old(self):
        assert self.old.running and self.running == [self.old]
        assert self.record is not None and self.record.process is self.owned
        assert not self.record.starting and self.record.spec == self.spec
        assert self.row["running"] and "starting" not in self.row
        assert self.harness.projection.read_launch_spec(KEY) == self.spec

    def tick(self, times=5):
        for _ in range(times):
            self.client.reconcile()

    def restarted_once(self, spec, *, launches=2):
        """One automatic start, with ``spec``, makes ``launches`` in all since ``begin``.

        The exit observation may already have started it when this is called.
        """

        def adopted():
            self.client.reconcile()
            return len(self.processes) >= launches and self.record.process is not None and self.record.process.running

        wait_until(adopted, timeout=5)
        self.tick()
        assert len(self.processes) == launches and self.running == self.processes[-1:]
        assert self.specs[-1] == spec == self.record.spec

    def timed_out_start(self, spec):
        """Start in a thread whose caller has its time-out answer when this returns."""

        self.monkeypatch.setattr(self.harness, "_start_timeout_seconds", 0.2)
        errors = []

        def run():
            try:
                self.client.start(spec)
            except DomainCommandError as error:
                errors.append(error.code)

        thread = Thread(target=run)
        thread.start()
        thread.join(5)
        assert not thread.is_alive() and errors == ["HARNESS_START_TIMEOUT"]
        self.monkeypatch.setattr(self.harness, "_start_timeout_seconds", 30.0)

    def settled(self):
        wait_until(lambda: not self.harness._start_inflight and self.harness._io.in_flight == 0, timeout=5)


@pytest.fixture
def rig(real_rig, monkeypatch):
    rig = _Replacement(*real_rig, monkeypatch)
    yield rig
    for hold in (rig.hold_launch, rig.hold_stop):
        if hold is not None:
            hold.set()
    rig.stop_failures.clear()


def _delivery(message_id):
    return HarnessDelivery(message_id, "conversation", "sender", "worker", "work")


def _bad(rig, trigger):
    if trigger == "missing-cwd":
        return replace(rig.spec, cwd=rig.app.test_workspace + "/missing"), "cwd does not exist"
    return replace(rig.spec, args=("--mode", "rpc")), "--mode"


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
@pytest.mark.parametrize("trigger", ["missing-cwd", "bad-arguments"])
def test_a_start_refused_before_the_stop_keeps_the_old_process(rig, trigger, managed):
    rig.begin(managed=managed)
    rows = rig.app.desired_state.load().harnesses
    changed, reason = _bad(rig, trigger)
    for _ in range(2):
        rig.refuse(changed, reason)
        rig.owns_old()
    assert reason in rig.row["error"] and "state" not in rig.row
    assert rig.client.streaming_generations() == rig.generations
    assert rig.app.desired_state.load().harnesses == rows
    assert not rig.client.drain_failed_events()
    rig.tick()
    rig.owns_old()
    assert not rig.stops
    rig.run(rig.new)
    assert not rig.old.running and rig.running == rig.processes[1:] and len(rig.processes) == 2
    assert rig.row["running"] and "error" not in rig.row


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
@pytest.mark.parametrize("action", ["stop", "delete"])
def test_the_kept_process_is_stopped_on_request(rig, action, managed):
    rig.begin(managed=managed)
    rig.refuse(*_bad(rig, "missing-cwd"))
    if action == "delete":
        assert destroy_agent(rig.app, "worker")["destroyed"]
        assert not rig.sentinel.exists()
    else:
        assert rig.client.remove("pi", "worker")
    assert not rig.old.running and not rig.running and rig.record is None


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_no_second_process_while_the_old_one_does_not_stop(rig, managed):
    rig.begin(managed=managed)
    rig.stop_failures[id(rig.old)] = 1000
    for spec in (rig.new, rig.new, rig.spec):
        rig.refuse(spec, "previous process did not stop: injected stop failure")
        rig.owns_old()
    assert "previous process did not stop" in rig.row["error"]
    rig.tick()
    rig.owns_old()
    assert not rig.client.streaming_actors()
    rig.old.session_ref = "session-1"
    assert rig.client.reconcile_session_refs() == {}
    with pytest.raises(DaemonRequestError):
        destroy_agent(rig.app, "worker")
    assert rig.sentinel.is_file() and rig.old.running


def test_a_start_works_once_the_stuck_process_has_ended(rig):
    rig.begin()
    rig.stop_failures[id(rig.old)] = 1000
    rig.refuse(rig.new, "did not stop")
    rig.stop_failures.clear()
    rig.old.running = False
    rig.run(rig.new)
    assert rig.running == rig.processes[1:] and len(rig.processes) == 2
    assert rig.record.spec == rig.new and "error" not in rig.row


def test_background_cleanup_of_the_stuck_process_restarts_the_old_configuration_once(rig):
    rig.begin()
    rig.stop_failures[id(rig.old)] = 1000
    rig.refuse(rig.new, "did not stop")
    rig.stop_failures.clear()

    def collected():
        rig.harness._io._orphan_processes.collect_once()
        return not rig.old.running

    wait_until(collected, timeout=5)
    rig.restarted_once(rig.spec)


def test_an_immediate_second_stop_goes_on_as_before(rig):
    rig.begin()
    rig.stop_failures[id(rig.old)] = 1
    rig.refuse(rig.new, "injected stop failure")
    wait_until(lambda: not rig.old.running, timeout=5)
    rig.restarted_once(rig.record.spec)


def test_a_launch_that_fails_after_the_stop_is_retried_as_before(rig):
    rig.begin()
    rig.launch_error = RuntimeError("injected launch failure")
    rig.refuse(rig.new, "injected launch failure")
    assert rig.record.process is None and rig.row["state"] == "retrying"
    rig.launch_error = None
    rig.restarted_once(rig.new)


def test_the_kept_process_keeps_its_deliveries_and_takes_new_ones(rig, monkeypatch):
    monkeypatch.setattr(rig.harness, "_agent_identity", _AgentIdentity("token"))
    rig.begin()
    assert rig.client.dispatch(_envelope(_delivery("m-1")))
    rig.refuse(*_bad(rig, "missing-cwd"))
    assert rig.client.pending_result_delivery_ids() == {"m-1"}
    assert not rig.client.dispatch(_envelope(_delivery("m-1")))
    assert rig.client.dispatch(_envelope(_delivery("m-2")))
    assert rig.old.turns == ["m-1", "m-2"]
    rig.old.results.append(HarnessResult("m-1", "worker", "completed"))
    claim, = rig.client.claim_results()
    assert rig.client.settle_result(claim.claim_token, "m-1")
    assert rig.client.pending_result_delivery_ids() == {"m-2"}


def test_the_kept_process_still_saves_its_session_in_its_own_row(rig):
    rig.begin(managed=True)
    rig.refuse(*_bad(rig, "missing-cwd"))
    before, = rig.app.desired_state.load().harnesses
    rig.old.session_ref = "session-1"
    assert list(rig.client.reconcile_session_refs().values()) == ["session-1"]
    after, = rig.app.desired_state.load().harnesses
    assert after == replace(before, session_ref="session-1") and after.cwd == rig.spec.cwd


def test_a_stuck_process_takes_no_delivery(rig, monkeypatch):
    monkeypatch.setattr(rig.harness, "_agent_identity", _AgentIdentity("token"))
    rig.begin()
    rig.stop_failures[id(rig.old)] = 1000
    rig.refuse(rig.new, "did not stop")
    for _ in range(2):
        assert not rig.client.dispatch(_envelope(_delivery("m-1"))) and not rig.old.turns
        assert rig.client.drain_results() == () and not rig.client.streaming_actors()
        rig.refuse(*_bad(rig, "missing-cwd"))


@pytest.mark.parametrize("stops", [False, True], ids=["still-running", "stopped-late"])
def test_the_manager_retries_a_timed_out_start_only_past_the_old_process(rig, monkeypatch, stops):
    rig.begin(managed=True)
    rig.hold_stop = Event()
    if not stops:
        rig.stop_failures[id(rig.old)] = 1000
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.2)
    errors = []

    def run():
        try:
            rig.run(rig.new)
        except DaemonRequestError as error:
            errors.append(error)

    thread = Thread(target=run)
    thread.start()
    assert rig.stopping.wait(5)
    wait_until(lambda: not rig.record.starting, timeout=5)
    rig.tick()
    rig.owns_old()
    rig.hold_stop.set()
    thread.join(10)
    assert not thread.is_alive() and len(errors) == (0 if stops else 1)
    rig.settled()
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 30.0)
    if stops:
        rig.tick()
        assert rig.running == rig.processes[-1:] and rig.record.spec == rig.new
    else:
        rig.owns_old()
        assert len(rig.processes) == 1
    rig.stop_failures.clear()
    rig.run(rig.new)
    assert rig.running == rig.processes[-1:] and rig.record.spec == rig.new


def test_a_start_the_io_port_refuses_keeps_the_old_process_usable(rig, monkeypatch):
    rig.begin()
    rig.settled()
    port, slots = rig.harness._io, 0
    while port._slots.acquire(blocking=False):
        slots += 1
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.2)
    rig.refuse(rig.new, "overloaded")
    port._slots.release(slots)
    wait_until(lambda: not rig.record.starting, timeout=5)
    rig.owns_old()
    assert rig.record.usable_process is rig.owned and not rig.harness._start_inflight


@pytest.mark.parametrize("when", ["during", "after"])
def test_an_old_process_that_ends_by_itself_is_restarted_once(rig, monkeypatch, when):
    from mobe.core.runtime.harness.actor import io_port

    rig.begin()
    if when == "during":
        check = io_port.validate_harness_cwd

        def ended(spec):
            rig.old.running = False
            check(spec)

        monkeypatch.setattr(io_port, "validate_harness_cwd", ended)
    changed, reason = _bad(rig, "missing-cwd")
    rig.refuse(changed, reason)
    if when == "during":
        monkeypatch.setattr(io_port, "validate_harness_cwd", check)
    rig.old.running = False
    rig.restarted_once(rig.spec)
    assert rig.record.early_exits == 1 and not rig.stops[1:]


@pytest.mark.parametrize("late", ["stopped-then-launched", "launch-fails", "still-running"])
def test_the_late_result_of_a_timed_out_start_decides(rig, late):
    rig.begin()
    if late == "still-running":
        rig.stop_failures[id(rig.old)] = 1000
    rig.hold_stop = Event()
    rig.timed_out_start(rig.new)
    assert rig.stopping.is_set()
    rig.owns_old()
    rig.tick()
    rig.owns_old()
    if late == "launch-fails":
        rig.launch_error = RuntimeError("injected launch failure")
    rig.hold_stop.set()
    rig.settled()
    if late == "still-running":
        rig.owns_old()
        rig.tick()
        rig.owns_old()
        assert "did not stop" in rig.row["error"]
        return
    assert not rig.old.running
    rig.launch_error = None
    rig.restarted_once(rig.spec, launches=3 if late == "stopped-then-launched" else 2)


def test_nothing_starts_while_the_late_launch_is_open(rig):
    rig.begin()
    rig.hold_launch = Event()
    rig.timed_out_start(rig.new)
    assert rig.launching.is_set() and not rig.old.running
    rig.tick(10)
    assert len(rig.processes) == 1 and not rig.record.starting
    release, rig.hold_launch = rig.hold_launch, None
    release.set()
    rig.settled()
    assert rig.processes[1] in rig.stops
    rig.restarted_once(rig.spec, launches=3)
