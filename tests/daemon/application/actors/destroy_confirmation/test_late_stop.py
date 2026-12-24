"""Deleting an Agent whose timed-out start returned a process that did not stop (#2279).

A successful stop is enough to settle a late start: the wrapper has confirmed that
nothing of it runs, while a program that was never spawned keeps liveness UNKNOWN.
"""

from dataclasses import replace
from subprocess import Popen
from threading import Event, Thread
from time import monotonic

import pytest

from mobe.core.edge.adapters.harness.agent_sdk import ClaudeAgentSdkProcess
from mobe.core.edge.api.request_catalog.agent.destroy.specs import ERROR_CODES
from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError, ProcessLiveness, ProcessLivenessState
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

    def end(self, how):
        """The program ends by itself while its stop still fails, or the clean-up stops it."""

        self.may_stop = how == "cleanup"
        if how == "own-exit":
            self.process.running = False
        self.collect()
        wait_until(lambda: self.stops == 2 and not self.harness.has_inflight_start("worker"), timeout=5)
        assert not self.process.running


@pytest.mark.parametrize("how", ["own-exit", "cleanup"])
def test_the_deletion_completes_once_the_late_process_has_ended(slow, monkeypatch, how):
    late = _Late(slow, monkeypatch)
    late.refused()
    late.end(how)
    slow.finish()


class _LateUnknown(_Late):
    """Pi and Agy: UNKNOWN with a pid while they run, DEAD only after a stop that worked."""

    def launch(self, spec):
        process = super().launch(spec)
        self.child, self.stopped, self.hold = Popen(["sleep", "60"]), False, Event()
        self.hold.set()
        process.pid, stop = self.child.pid, process.stop

        def stop_process():
            stop()
            assert self.hold.wait(20)
            self.stopped = True

        process.stop = stop_process
        process.liveness = lambda: ProcessLiveness(
            ProcessLivenessState.DEAD if self.stopped else ProcessLivenessState.UNKNOWN, observed=True, pid=process.pid)
        return process

    def exit(self):
        self.child.kill()
        self.child.wait()
        self.process.running, self.may_stop = False, True


@pytest.fixture
def unknown(slow, monkeypatch):
    late = _LateUnknown(slow, monkeypatch)
    yield late
    late.hold.set()
    late.child.kill()
    late.child.wait()


def _settled(slow, late):
    late.exit()
    for _ in range(3):
        late.collect()
    wait_until(lambda: not slow.harness.has_inflight_start("worker"), timeout=5)
    assert late.stops == 2


def test_the_deletion_completes_once_a_process_of_unknown_liveness_has_ended(slow, unknown):
    unknown.refused()
    _settled(slow, unknown)
    slow.finish()


def test_automatic_starts_resume_once_a_process_of_unknown_liveness_has_ended(slow, unknown):
    slow.now += 1000.0
    slow.client.reconcile()
    assert slow.starts == 1
    _settled(slow, unknown)

    def adopted():
        slow.client.reconcile()
        return slow.record.process is not None

    wait_until(adopted, timeout=5)
    assert slow.starts == 2


def test_the_last_stop_of_an_ended_process_does_not_hold_up_the_clean_up(slow, unknown):
    unknown.hold.clear()
    unknown.exit()
    before = monotonic()
    for _ in range(3):
        unknown.collect()
        slow.client.reconcile()
    assert monotonic() - before < 2
    wait_until(lambda: unknown.stops == 2, timeout=5)
    unknown.refused()
    unknown.hold.set()
    wait_until(lambda: not slow.harness.has_inflight_start("worker"), timeout=5)
    slow.finish()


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
    late.end("cleanup")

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
    late.end("cleanup")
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
