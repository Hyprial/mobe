"""Deleting an Agent whose timed-out start returned a process that did not stop (#2279).

Only a stop that worked settles a late start; each tick repeats a failed one.  Nothing else
is an end: a pid can name an earlier child of the same process, and an identity that cannot
be read says nothing.
"""

from dataclasses import replace
from subprocess import Popen
from threading import Event, Thread
from time import monotonic

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess
from mobe.core.edge.api.request_catalog.agent.destroy.specs import ERROR_CODES
from mobe.core.runtime.harness.actor.io_port import _PID_REUSED
from mobe.core.runtime.harness.runtime.ports import HarnessesStopped, StopHarnessesCommand
from mobe.core.runtime.harness.streaming import StreamingTurnProcess
from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError, OwnedProcessGroup, ProcessLiveness, ProcessLivenessState
from tests.daemon.application.actors.destroy_confirmation.test_review_recovery import _confirm, _detached_launch
from tests.daemon.application.actors.destroy_confirmation.test_slow_start import (
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    slow as slow,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.test_agent_sdk_force_stop import _IdleClient, _spec

STARTING = "The Agent was not deleted: it is still starting. Wait until the start has ended, then delete it again."
UNCONFIRMED = (
    "The Agent was not deleted: it is not confirmed that its program has stopped. "
    "If it still runs, end it, then delete the Agent again. If that is still refused, restart the daemon."
)
TERMINAL = (
    "The Agent was not deleted: the terminal service cannot be checked. "
    "Make sure it works, then delete the Agent again."
)


def _refusal(app):
    with pytest.raises(DaemonRequestError) as refusal:
        _confirm(app, "destroy", app.agents.require("worker"))
    return refusal.value.code, str(refusal.value)


class _Late:
    """One start that timed out; its process came later and its cleanup stop failed."""

    def __init__(self, slow, monkeypatch, known=True):
        self.slow, self.harness, self.known = slow, slow.harness, known
        self.stops, self.may_stop, self.returned = 0, False, Event()
        orphans = self.harness._io._orphan_processes
        self.collect = orphans.collect_once
        monkeypatch.setattr(orphans, "collect_once", lambda: 0)
        launch, slow.launch = slow.launch, self.launch
        self.start_process = launch
        with monkeypatch.context() as short:
            short.setattr(self.harness, "_start_timeout_seconds", 0.2)
            starter = Thread(target=self.start)
            starter.start()
            starter.join(10)
        assert not starter.is_alive() and self.code == "HARNESS_START_TIMEOUT"
        self.returned.set()
        wait_until(lambda: self.stops == 1 and self.harness._io.in_flight == 0, timeout=5)
        self.process = slow.launcher.launches[0][2]
        slow.launch = launch

    def start(self):
        try:
            self.slow.client.start(self.slow.spec)
        except DomainCommandError as error:
            self.code = error.code

    def launch(self, spec):
        process = self.start_process(spec)
        stop = process.stop

        def stop_process():
            self.stops += 1
            if not self.may_stop:
                raise OSError("injected stop failure")
            stop()

        def liveness():
            if not self.known:
                return ProcessLiveness(ProcessLivenessState.UNKNOWN, observed=False)
            state = ProcessLivenessState.ALIVE if process.running else ProcessLivenessState.DEAD
            return ProcessLiveness(state, observed=True)

        process.stop, process.liveness = stop_process, liveness
        assert self.returned.wait(10)
        return process

    def refused(self):
        assert _refusal(self.slow.app) == ("LIFECYCLE_OPERATION_UNSETTLED", UNCONFIRMED)
        assert self.slow.sentinel.is_file() and self.harness.has_inflight_start("worker")

    def end(self):
        """The clean-up stops the program."""

        self.may_stop = True
        self.collect()
        wait_until(lambda: self.stops >= 2 and not self.harness.has_inflight_start("worker"), timeout=5)
        assert not self.process.running


def test_the_deletion_completes_once_the_clean_up_stopped_the_late_process(slow, monkeypatch):
    late = _Late(slow, monkeypatch)
    late.refused()
    late.end()
    slow.finish()


class _Client(_IdleClient):
    """A connected client whose child ignores every request to stop."""

    running = True

    def __init__(self, pid):
        self.pid = pid


class _LateReal(_Late):
    """A real ``StreamingTurnProcess`` and a real child that its stop cannot end until ``deadly``.

    ``direct`` has no liveness probe, like Pi and Agy; ``group`` probes its process
    group, like Claude and Codex. Nobody reaps the child once the manager thread ended.
    """

    deadly = False

    def __init__(self, slow, monkeypatch, shape):
        self.shape, self.signals, self.children = shape, 0, []
        super().__init__(slow, monkeypatch)
        self.process.running = False
        self.registry = self.harness._io._orphan_processes._registry
        self.monkeypatch = monkeypatch
        assert not self.real._thread.is_alive() and self.lives()

    def launch(self, spec):
        self.start_process(spec)
        self.group = OwnedProcessGroup(label="test")
        self.real = StreamingTurnProcess(
            harness="pi", label="test", thread_name="late-real", client_factory=self.connect,
            reconnect_delay_seconds=0.01, stop_timeout_seconds=0.3, force_stop_join_seconds=0.3,
            force_stop=self.signal,
            force_stopped=self.group.stopped if self.shape == "group" else lambda: self.child.poll() is not None,
            liveness_probe=self.group.liveness if self.shape == "group" else None,
            actor_host_fallback=standalone_actor_host_registry,
        )
        assert self.real.wait_ready(timeout=5)
        stop = self.real.stop

        def counted_stop():
            self.stops += 1
            stop()

        self.real.stop = counted_stop
        assert self.returned.wait(10)
        return self.real

    def connect(self):
        self.children.append(Popen(["sleep", "120"], start_new_session=self.shape == "group"))
        if self.shape == "group":
            self.group.register(self.child.pid)
        return _Client(self.child.pid)

    def reconnect(self):
        """The child ends and the process replaces it, as after a lost connection."""

        old = self.child
        old.kill()
        old.wait()
        self.real._io_requests.put(object())
        wait_until(lambda: self.child is not old and self.real.pid == self.child.pid, timeout=5)

    @property
    def child(self):
        return self.children[-1]

    @property
    def owner(self):
        (late,) = self.harness._late_processes.values()
        return late.process

    def signal(self):
        self.signals += 1
        if self.deadly:
            self.child.kill()
            self.child.wait()

    def lives(self):
        return self.child.poll() is None

    def look(self, times=3):
        for _ in range(times):
            self.collect()
            self.slow.client.reconcile()

    def settled(self):
        self.look()
        return not self.harness.has_inflight_start("worker")


def _end(late):
    for child in late.children:
        child.kill()
        child.wait()


@pytest.fixture(params=["direct", "group"])
def real(request, slow, monkeypatch):
    late = _LateReal(slow, monkeypatch, request.param)
    yield late
    _end(late)


def test_a_stop_request_and_an_ended_thread_do_not_count_as_the_end(slow, real):
    slow.now += 1000.0
    real.look()
    assert real.lives() and slow.starts == 1
    real.refused()
    real.look()
    real.refused()
    assert real.lives()


def test_the_deletion_completes_once_a_later_stop_worked(slow, real):
    real.refused()
    real.deadly = True
    wait_until(real.settled, timeout=5)
    stops, signals = real.stops, real.signals
    real.look()
    assert (real.stops, real.signals) == (stops, signals) and not real.lives()
    slow.finish()


def test_automatic_starts_resume_once_a_later_stop_worked(slow, real):
    slow.now += 1000.0
    real.look()
    assert slow.starts == 1
    real.deadly = True

    def adopted():
        real.look(1)
        return slow.record.process is not None

    wait_until(adopted, timeout=5)
    assert slow.starts == 2 and not real.lives()


def test_an_end_by_itself_after_a_failed_stop_is_confirmed_by_the_next_stop(slow, monkeypatch):
    """The process group of Claude and Codex. A Pi client never confirms it: known limit, daemon restart."""

    late = _LateReal(slow, monkeypatch, "group")
    try:
        late.refused()
        late.child.kill()
        late.child.wait()
        wait_until(late.settled, timeout=5)
        slow.finish()
    finally:
        _end(late)


@pytest.mark.parametrize("shape", ["direct", "group"])
def test_the_end_of_an_earlier_child_does_not_free_the_agent(slow, monkeypatch, shape):
    """The process replaces its child between the identity check and the stop."""

    orphans, late = slow.harness._io._orphan_processes, object.__new__(_LateReal)
    observe, swapped = orphans.observe_stop, []

    def replaced_after_the_check(*args, **kwargs):
        if not swapped:
            swapped.append(late.child)
            late.reconnect()
        return observe(*args, **kwargs)

    monkeypatch.setattr(orphans, "observe_stop", replaced_after_the_check)
    try:
        late.__init__(slow, monkeypatch, shape)
        assert swapped[0].poll() is not None and late.child is not swapped[0]
        assert not late.settled()
        late.refused()
        with pytest.raises(RuntimeError):
            late.owner.stop()
        assert late.lives() and not late.settled()
        late.refused()
    finally:
        _end(late)


@pytest.mark.parametrize("shape", ["direct", "group"])
def test_a_managed_start_past_its_deadline_settles_once_a_later_stop_worked(slow, monkeypatch, shape):
    late = object.__new__(_LateReal)
    late.slow, late.harness, late.shape, late.stops, late.signals, late.children = slow, slow.harness, shape, 0, 0, []
    late.collect, late.returned, launched = slow.harness._io._orphan_processes.collect_once, Event(), Event()
    start, slow.launch = slow.launch, late.launch
    late.start_process = lambda spec: (start(spec), launched.set())[0]
    manager = slow.app._lifecycle_manager
    engine = manager._effects_engine
    monkeypatch.setattr(engine, "_completion_timeout", 0.05)
    manager.submit(LifecycleOperation.create("late", slow.app._lifecycle_spec(slow.spec)))
    try:
        assert launched.wait(5)
        with engine._started_lock:
            engine._started["late"] = monotonic() - engine._operation_deadline - 1
        wait_until(lambda: bool(slow.harness._lifecycle_ensure_failure_fences), timeout=5)
        late.returned.set()
        wait_until(lambda: late.stops >= 2, timeout=10)
        slow.launcher.launches[0][2].running = False
        late.refused()
        late.deadly = True
        assert manager.wait("late", timeout=15).error_code == "LIFECYCLE_OPERATION_TIMEOUT"
        assert late.settled() and not late.lives()
        slow.finish()
    finally:
        late.returned.set()
        late.deadly = True
        _end(late)


@pytest.mark.parametrize("unreadable", ["pid", "identity"])
def test_a_pid_or_identity_that_cannot_be_read_does_not_count_as_the_end(slow, real, unreadable):
    if unreadable == "pid":
        real.real._client.pid = None
        assert real.real.pid is None
    else:
        real.monkeypatch.setattr(real.registry, "_identity_reader", lambda pid: None)
        real.monkeypatch.setattr(OwnedProcessGroup, "_process_birth_identity", staticmethod(lambda pid: None))
    stops = real.stops
    for _ in range(2):
        assert not real.settled()
        real.refused()
    assert real.lives() and real.stops > stops


@pytest.mark.parametrize("known", [True, False], ids=["still-running", "unknown"])
def test_the_deletion_stays_refused_without_a_confirmed_end(slow, monkeypatch, known):
    late = _Late(slow, monkeypatch, known)
    if not known:
        late.process.running = False
    for _ in range(2):
        late.collect()
        slow.client.reconcile()
        late.refused()
    late.may_stop = True


@pytest.fixture
def stranger():
    program = Popen(["sleep", "120"])
    yield program
    program.kill()
    program.wait()


def _pid_goes_to(late, stranger):
    """The saved pid is now the one of a program that is not ours; the saved birth stays."""

    ((start, event),) = late.harness._late_processes.items()
    assert event.identity_marker is not None
    late.harness._late_processes[start] = replace(event, pid=stranger.pid)


@pytest.mark.parametrize("shutdown", [False, True], ids=["tick", "shutdown"])
def test_a_pid_that_another_program_has_now_is_the_end(slow, real, stranger, shutdown):
    _end(real)
    _pid_goes_to(real, stranger)
    real.real._client.pid = stranger.pid
    if shutdown:
        command = StopHarnessesCommand("stop", int((monotonic() + 5) * 1000))
        stopped = slow.client.call(command, HarnessesStopped, timeout=10)
        assert stopped.drain_complete and not stopped.remaining
        assert not real.harness._late_processes and not real.harness._start_inflight
    else:
        wait_until(real.settled, timeout=5)
        slow.finish()
    assert stranger.poll() is None


def test_a_newer_child_still_counts_when_the_old_pid_is_taken(slow, real, stranger):
    _pid_goes_to(real, stranger)
    real.look()
    real.refused()
    assert real.lives()
    real.deadly = True
    wait_until(real.settled, timeout=5)
    assert not real.lives() and stranger.poll() is None
    slow.finish()


def test_a_newer_child_whose_pid_cannot_be_read_still_counts(slow, real, stranger):
    _pid_goes_to(real, stranger)
    real.real._client.pid = None
    real.look()
    real.refused()
    assert real.lives() and real.owner is not None
    real.real._client.pid = real.child.pid
    real.deadly = True
    wait_until(real.settled, timeout=5)
    assert not real.lives() and stranger.poll() is None
    slow.finish()


def test_the_text_of_an_error_does_not_show_the_end(slow, real):
    def refuse():
        raise RuntimeError(_PID_REUSED)

    with real.monkeypatch.context() as failing:
        failing.setattr(real.real, "stop", refuse)
        real.look()
        real.refused()
        assert real.lives() and real.owner is not None
    real.deadly = True
    wait_until(real.settled, timeout=5)
    slow.finish()


def test_automatic_starts_wait_for_the_end_of_the_late_process(slow, monkeypatch):
    late = _Late(slow, monkeypatch)
    slow.now += 1000.0
    for _ in range(3):
        slow.client.reconcile()
        assert slow.starts == 1
    late.end()

    def adopted():
        slow.client.reconcile()
        return slow.record.process is not None

    wait_until(adopted, timeout=5)
    slow.client.reconcile()
    assert slow.starts == 2 and not late.process.running


def test_the_start_slot_is_freed_with_the_late_process(slow, monkeypatch):
    """One start thread gives four slots: the late start has one, starts of another Agent the rest.

    The width is a whole number, as in the product: the report of stuck starts slices with it.
    The refused start is removed, or the tick that frees the slot would start it by itself.
    """

    late, inflight = _Late(slow, monkeypatch), slow.harness._start_inflight
    monkeypatch.setattr(slow.harness, "_start_admission_width", 1)
    others = {f"other-{number}": (f"pi:other-{number}", "other", "pi") for number in range(3)}
    inflight.update(others)
    try:
        other = replace(slow.spec, member="second")
        with pytest.raises(DomainCommandError, match="start admission is full"):
            slow.client.start(other)
        slow.client.remove("pi", "worker", "second")
        late.end()
        slow.client.reconcile()
        slow.client.start(other)
        assert slow.starts == 2 and not slow.harness._late_processes
    finally:
        for start in others:
            inflight.pop(start)


def test_a_late_program_stopped_before_it_was_spawned_does_not_block_the_deletion(slow, monkeypatch, actor_host):
    returned, processes, errors = Event(), [], []
    launch = slow.launch

    def launch_unspawned(_spec_of_member):
        processes.append(ClaudeAgentSdkProcess(_spec(), client_factory=_IdleClient, actor_host=actor_host))
        assert returned.wait(10)
        return processes[0]

    def start():
        try:
            slow.client.start(slow.spec)
        except DomainCommandError as error:
            errors.append(error.code)

    slow.launch = launch_unspawned
    with monkeypatch.context() as short:
        short.setattr(slow.harness, "_start_timeout_seconds", 0.2)
        starter = Thread(target=start)
        starter.start()
        starter.join(10)
    slow.launch = launch
    try:
        assert not starter.is_alive() and errors == ["HARNESS_START_TIMEOUT"]
        returned.set()
        wait_until(lambda: not slow.harness.has_inflight_start("worker"), timeout=10)
        assert not processes[0].running
        assert processes[0].liveness().state is ProcessLivenessState.UNKNOWN
        slow.finish()
    finally:
        returned.set()
        for process in processes:
            process.stop()


def test_a_refused_deletion_says_that_the_agent_is_still_starting(slow):
    slow.release = Event()
    starter = Thread(target=slow.client.start, args=(slow.spec,))
    starter.start()
    try:
        assert slow.held.wait(5)
        assert _refusal(slow.app) == ("LIFECYCLE_OPERATION_UNSETTLED", STARTING)
    finally:
        slow.release.set()
        starter.join(10)
    slow.release = None
    slow.finish()


def test_a_refused_deletion_says_that_a_running_program_did_not_stop(slow):
    slow.client.start(slow.spec)
    process = slow.launcher.launches[-1][2]
    stop = process.stop

    def fail():
        raise OSError("injected stop failure")

    process.stop = fail
    code, text = _refusal(slow.app)
    assert text == UNCONFIRMED and code in ERROR_CODES
    assert process.running and slow.sentinel.is_file()
    process.stop = stop
    slow.finish()


@pytest.mark.parametrize("code", ["HARNESS_IO_FAILED", "LIFECYCLE_OPERATION_TIMEOUT", "LIFECYCLE_MANAGER_UNAVAILABLE", "SUBMIT_OUTCOME_UNKNOWN"])
def test_a_failure_that_leaves_the_stop_open_says_it_is_not_confirmed(slow, monkeypatch, code):
    slow.client.start(slow.spec)

    def fail(operation):
        raise DaemonRequestError(code, "private detail /not/for/users")

    stop_failed = code in {"HARNESS_IO_FAILED", "LIFECYCLE_OPERATION_TIMEOUT"}
    with monkeypatch.context() as fault:
        fault.setattr(slow.app, "_run_lifecycle_operation", fail)
        text = _refusal(slow.app)[1]
        assert text == UNCONFIRMED if stop_failed else text.startswith("Agent deletion did not complete")
    assert slow.sentinel.is_file()
    slow.finish()


@pytest.mark.parametrize("service", ["does-not-start", "stays-unclear"])
def test_a_refused_deletion_says_that_the_terminal_service_cannot_be_checked(
    real_rig, monkeypatch, tmp_path_factory, service,
):
    app, launcher, agent, spec, sentinel, supervisor = _detached_launch(
        real_rig, monkeypatch, tmp_path_factory.mktemp("hc"),
    )

    def ensure_running():
        if service == "does-not-start":
            raise RuntimeError("private detail /not/for/users")

    monkeypatch.setattr(supervisor, "core_absent", lambda: False)
    monkeypatch.setattr(supervisor, "member_roles_snapshot", lambda keys: None)
    monkeypatch.setattr(supervisor, "ensure_running", ensure_running)
    try:
        assert _refusal(app) == ("DAEMON_ERROR", TERMINAL)
        assert sentinel.is_file() and not launcher.launches
    finally:
        supervisor.close_for_daemon_shutdown()
