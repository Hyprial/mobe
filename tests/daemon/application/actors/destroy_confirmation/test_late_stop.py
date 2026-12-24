"""Deleting an Agent whose timed-out start returned a process that did not stop (#2279).

A successful stop is enough to settle a late start: the wrapper has confirmed that
nothing of it runs, while a program that was never spawned keeps liveness UNKNOWN.
"""

from dataclasses import replace
from pathlib import Path
from subprocess import Popen
from threading import Event, Thread
from time import monotonic

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.processes import orphan_processes
from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess
from mobe.core.edge.api.request_catalog.agent.destroy.specs import ERROR_CODES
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
        wait_until(lambda: self.stops == 2 and not self.harness.has_inflight_start("worker"), timeout=5)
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
    """A real ``StreamingTurnProcess`` and a real child that its stop cannot end.

    ``direct`` has no liveness probe, like Pi and Agy; ``group`` probes its process
    group, like Claude and Codex. Nobody reaps the child once the manager thread ended.
    """

    def __init__(self, slow, monkeypatch, shape):
        self.shape, self.signals, self.child = shape, 0, None
        super().__init__(slow, monkeypatch)
        self.process.running = False
        self.registry = self.harness._io._orphan_processes._registry
        self.monkeypatch = monkeypatch
        assert not self.real._thread.is_alive() and self.lives()

    def launch(self, spec):
        self.start_process(spec)
        self.child = Popen(["sleep", "120"], start_new_session=self.shape == "group")
        group = OwnedProcessGroup(label="test")
        if self.shape == "group":
            group.register(self.child.pid)
        self.real = StreamingTurnProcess(
            harness="pi", label="test", thread_name="late-real", client_factory=lambda: _Client(self.child.pid),
            stop_timeout_seconds=0.3, force_stop_join_seconds=0.3,
            force_stop=self.signal, force_stopped=lambda: False,
            liveness_probe=group.liveness if self.shape == "group" else None,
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

    def signal(self):
        self.signals += 1

    def lives(self):
        return Path(f"/proc/{self.child.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in "ZX"

    def look(self, times=3):
        for _ in range(times):
            self.collect()
            self.slow.client.reconcile()

    def exit(self, *, reaped):
        self.child.kill()
        if reaped:
            self.child.wait()
        else:
            wait_until(lambda: not self.lives(), timeout=5)

    def settled(self):
        self.look()
        return not self.harness.has_inflight_start("worker")


@pytest.fixture(params=["direct", "group"])
def real(request, slow, monkeypatch):
    late = _LateReal(slow, monkeypatch, request.param)
    yield late
    late.child.kill()
    late.child.wait()


def test_a_stop_request_and_an_ended_thread_do_not_count_as_the_end(slow, real):
    slow.now += 1000.0
    real.look()
    assert real.lives() and slow.starts == 1
    real.refused()
    real.look()
    real.refused()
    assert real.lives()


@pytest.mark.parametrize("reaped", [True, False], ids=["reaped", "not-reaped"])
def test_the_deletion_completes_once_the_program_itself_has_ended(slow, real, reaped):
    real.refused()
    real.exit(reaped=reaped)
    stops, signals = real.stops, real.signals
    assert real.settled()
    real.look()
    assert (real.stops, real.signals) == (stops, signals)
    slow.finish()


def test_automatic_starts_resume_once_the_program_itself_has_ended(slow, real):
    slow.now += 1000.0
    real.look()
    assert slow.starts == 1
    real.exit(reaped=True)

    def adopted():
        real.look(1)
        return slow.record.process is not None

    wait_until(adopted, timeout=5)
    assert slow.starts == 2


@pytest.mark.parametrize("shape", ["direct", "group"])
def test_a_managed_start_past_its_deadline_settles_once_the_program_has_ended(slow, monkeypatch, shape):
    """Its own retries of the stop end too, without another stop or signal."""

    late = object.__new__(_LateReal)
    late.slow, late.harness, late.shape, late.stops, late.signals = slow, slow.harness, shape, 0, 0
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
        late.exit(reaped=True)
        assert late.settled()
        stops, signals = late.stops, late.signals
        assert manager.wait("late", timeout=15).error_code == "LIFECYCLE_OPERATION_TIMEOUT"
        assert (late.stops, late.signals) == (stops, signals)
        slow.finish()
    finally:
        late.returned.set()
        late.child.kill()
        late.child.wait()
        late.real._force_stopped = lambda: True


def test_a_reused_pid_counts_as_the_end_and_is_not_signalled(slow, real):
    real.monkeypatch.setattr(real.registry, "_identity_reader", lambda pid: "proc:1")
    signals = real.signals
    assert real.settled()
    assert real.lives() and real.signals == signals
    slow.finish()


def test_an_unreadable_identity_does_not_count_as_the_end(slow, real):
    real.monkeypatch.setattr(real.registry, "_identity_reader", lambda pid: None)
    if real.shape == "direct":
        real.monkeypatch.setattr(orphan_processes, "probe_process_group_or_pid", lambda pid: ProcessLiveness(
            ProcessLivenessState.ALIVE, observed=True, pid=pid))
    assert not real.settled()
    real.refused()


@pytest.mark.parametrize("known", [True, False], ids=["still-running", "unknown"])
def test_the_deletion_stays_refused_without_a_confirmed_end(slow, monkeypatch, known):
    late = _Late(slow, monkeypatch, known)
    if not known:
        late.process.running = False
    for _ in range(2):
        late.collect()
        slow.client.reconcile()
        late.refused()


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
    late = _Late(slow, monkeypatch)
    monkeypatch.setattr(slow.harness, "_start_admission_width", 0.25)
    other = replace(slow.spec, member="second")
    with pytest.raises(DomainCommandError, match="start admission is full"):
        slow.client.start(other)
    late.end()
    slow.client.start(other)
    assert slow.starts == 2 and not slow.harness._start_stops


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
