"""Deleting an Agent whose start is slow, timed out, failed or still in flight (#1903)."""

import time
from pathlib import Path
from threading import Event, Thread

import pytest

from mobe.core.app.composition.views import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from tests.support.agent_destroy import destroy_agent
from tests.support.members.model_binding import bind_launch
from tests.support.restore_round import empty_terminal_host
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path

class _InjectedStartFailure(Exception):
    """A launch failure the terminal path passes on; it reports a RuntimeError as a lost host."""




class _Slow:
    """One Agent with one member, and a launcher whose starts can be held or refused."""

    def __init__(self, app, launcher, monkeypatch):
        self.app, self.launcher, self.monkeypatch = app, launcher, monkeypatch
        self.client, self.harness = app._harnesses, app._harnesses.actor
        self.now, self.fails, self.starts = 100.0, False, 0
        self.held, self.release = Event(), None
        self.launch = launcher.start
        connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=None)
        monkeypatch.setattr(self.harness, "_automatic_restore_allowed", connector.automatic_restore_allowed)
        monkeypatch.setattr(self.harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
        monkeypatch.setattr(self.harness, "_clock", lambda: self.now)
        monkeypatch.setattr(self.harness, "_restart_backoff_seconds", 10.0)
        monkeypatch.setattr(launcher, "start", self.start)
        app.handle("agent.create", {"name": "worker"})
        self.sentinel = Path(app.agents.resolve_workspace_path("worker")) / "retained"
        self.sentinel.touch()
        self.spec = bind_launch(
            app,
            HarnessLaunchSpec("pi", "worker", True, member="helper", cwd=app.test_workspace),
        )

    def use_worker(self):
        """The member is daemon-owned: only it restarts without a desired row."""

        self.spec = HarnessLaunchSpec("jev", "worker", True, member="helper", cwd=self.app.test_workspace)

    def start(self, spec):
        self.starts += 1
        if self.release is not None:
            self.held.set()
            assert self.release.wait(20)
        if self.fails:
            raise _InjectedStartFailure("injected start failure")
        return self.launch(spec)

    @property
    def record(self):
        return self.harness._records.get(f"{self.spec.harness}:helper")

    def managed_start(self, operation_id="managed-start"):
        self.app._run_lifecycle_operation(LifecycleOperation.create(operation_id, self.app._lifecycle_spec(self.spec)))

    def exit(self):
        self.launcher.launches[-1][2].stop()

        def exited():
            self.client.reconcile()
            return self.record.restart_after == self.now + 10.0

        wait_until(exited, timeout=3)

    def exit_and_restart(self):
        """The running process exits; its automatic restart fails and is not harvested."""

        self.exit()
        self.fails = True
        starts = self.starts
        self.now += 11.0
        self.client.reconcile()
        wait_until(lambda: self.record.completed_start is not None, timeout=3)
        assert self.starts == starts + 1

    def fail_start(self, origin):
        """Leave a failed start behind whose next automatic attempt is only slow for its time."""

        if origin == "restart":
            self.managed_start()
            self.exit_and_restart()
            self.client.reconcile()
        else:
            self.fails = True
            with pytest.raises(DomainCommandError, match="injected start failure") as failure:
                self.client.start(self.spec)
            assert failure.value.code == "HARNESS_START_FAILED"
        assert self.record is not None and self.record.process is None and not self.record.starting
        assert self.record.restart_after > self.now
        assert not self.harness._start_inflight

    def nothing_starts(self):
        """Starts would succeed again and every retry is due, yet nothing is launched."""

        self.fails = False
        launches, starts = len(self.launcher.launches), self.starts
        for _ in range(4):
            self.now += 100.0
            self.client.reconcile()
            assert not self.harness._start_inflight
        assert (len(self.launcher.launches), self.starts) == (launches, starts)

    def step(self):
        planned = self.app.agents.find_destroy_plan("worker")
        return None if planned is None else planned[0].step

    def finish(self):
        assert destroy_agent(self.app, "worker")["destroyed"]
        assert self.step() is None and self.record is None and not self.sentinel.exists()
        assert not self.app.desired_state.load().harnesses
        assert not any(process.running for _, _, process in self.launcher.launches)
        self.nothing_starts()


@pytest.fixture
def slow(real_rig, monkeypatch):
    with empty_terminal_host():
        yield _Slow(*real_rig, monkeypatch)


@pytest.mark.parametrize("origin", ["restart", "explicit"])
def test_the_retry_of_a_failed_start_ends_with_the_deletion(slow, monkeypatch, origin):
    if origin == "explicit":
        slow.use_worker()
    slow.fail_start(origin)

    def interrupted(_agent):
        raise OSError("injected interruption")

    with monkeypatch.context() as fault:
        fault.setattr(slow.app, "_settle_destroy_launches", interrupted)
        with pytest.raises(OSError, match="injected interruption"):
            destroy_agent(slow.app, "worker")
    assert slow.step() == "1" and slow.record is not None
    slow.nothing_starts()
    assert slow.sentinel.is_file()
    slow.finish()


@pytest.mark.parametrize("outcome", ["failed", "started"])
@pytest.mark.parametrize("desired", [False, True], ids=["first", "desired"])
@pytest.mark.parametrize("managed", [False, True], ids=["explicit", "managed"])
def test_a_slow_start_keeps_the_folder(slow, managed, desired, outcome):
    if desired:
        slow.app.desired_state.upsert_harness(slow.spec)
    slow.fails, slow.release = outcome == "failed", Event()
    failures = []

    def start():
        try:
            slow.managed_start() if managed else slow.client.start(slow.spec)
        except (DaemonRequestError, DomainCommandError) as error:
            failures.append(error)

    starter = Thread(target=start)
    starter.start()
    try:
        assert slow.held.wait(5)
        assert len(slow.harness._start_inflight) == 1 and slow.harness.has_inflight_start("worker")
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(slow.app, "worker")
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        assert slow.step() == "1" and slow.sentinel.is_file()
        assert len(slow.harness._start_inflight) == 1 and slow.harness.has_inflight_start("worker")
    finally:
        slow.release.set()
        starter.join(20)
    assert not starter.is_alive()
    if outcome == "failed":
        failure, = failures
        assert failure.code == "HARNESS_START_FAILED" and "injected start failure" in str(failure)
    wait_until(lambda: not slow.harness._start_inflight, timeout=3)
    slow.release = None
    slow.nothing_starts()
    slow.finish()


@pytest.mark.parametrize("exit_first", [False, True], ids=["binding", "returned-restart"])
def test_a_failed_start_kept_by_a_refused_deletion_is_not_retried(slow, exit_first):
    if exit_first:
        slow.managed_start()
        slow.exit_and_restart()
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(slow.app, "worker")
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        slow.client.reconcile()
    else:
        slow.use_worker()
        slow.fail_start("explicit")
        closes = []

        class Binding:
            def close(self):
                closes.append(self)
                if len(closes) < 4:
                    raise OSError("injected close failure")

        assert slow.client.bind_liveness(slow.spec.harness, "helper", Binding())
        with pytest.raises(DaemonRequestError):
            destroy_agent(slow.app, "worker")
        assert closes
    assert slow.step() == "1" and slow.sentinel.is_file()
    assert slow.record is not None and slow.record.process is None
    assert not slow.harness._start_inflight
    slow.nothing_starts()
    slow.finish()


def _hold_the_admitted_restart(slow):
    """Pause an automatic restart directly after its admission, before it is launched."""

    allowed, admitted, proceed = slow.harness._automatic_restore_allowed, Event(), Event()

    def held(spec):
        answer = allowed(spec)
        admitted.set()
        assert proceed.wait(20)
        return answer

    slow.monkeypatch.setattr(slow.harness, "_automatic_restore_allowed", held)
    return admitted, proceed


def _after_the_early_check(slow, action):
    """Run ``action`` once, directly after the deletion found no start in flight."""

    ask, asked = slow.harness.has_inflight_start, []

    def answer(actor):
        result = ask(actor)
        if not asked:
            asked.append(result)
            action()
        return result

    slow.monkeypatch.setattr(slow.harness, "has_inflight_start", answer)
    return asked


@pytest.mark.parametrize(("phase", "desired"), [
    ("starting", False), ("starting", True), ("timed-out", False), ("timed-out", True), ("stopped", True),
])
@pytest.mark.parametrize("early", [True, False], ids=["before-check", "after-check"])
def test_a_restart_admitted_before_the_plan_keeps_the_folder(slow, early, phase, desired):
    if not desired:
        slow.use_worker()
    slow.client.start(slow.spec)
    if desired:
        slow.app.desired_state.upsert_harness(slow.spec)
    slow.exit()
    slow.release = Event()
    if phase == "timed-out":
        slow.monkeypatch.setattr(slow.harness, "_start_timeout_seconds", 0.2)
    slow.now += 11.0
    (admitted, proceed), failures = _hold_the_admitted_restart(slow), []

    def stop():
        try:
            slow.app._run_lifecycle_operation(
                LifecycleOperation.deactivate("ordinary-stop", slow.app._lifecycle_spec(slow.spec))
            )
        except DaemonRequestError as error:
            failures.append(error.code)

    threads = [Thread(target=slow.client.reconcile)]
    if phase == "stopped":
        threads.append(Thread(target=stop))

    def start():
        proceed.set()
        assert slow.held.wait(5)
        if phase == "timed-out":
            wait_until(lambda: not slow.record.starting, timeout=3)
        if phase == "stopped":
            wait_until(lambda: slow.record is None, timeout=5)

    threads[0].start()
    try:
        assert admitted.wait(5)
        if phase == "stopped":
            threads[1].start()
            wait_until(lambda: slow.app._state_persistence.settled_journal.pending(), timeout=3)
        if early:
            settle = slow.app._settle_destroy_launches
            slow.monkeypatch.setattr(
                slow.app, "_settle_destroy_launches", lambda agent: (start(), settle(agent))[1]
            )
        else:
            asked = _after_the_early_check(slow, start)
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(slow.app, "worker")
        assert early or asked == [False]
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        assert slow.step() == "1" and slow.sentinel.is_file()
        assert len(slow.harness._start_inflight) == 1 and slow.harness.has_inflight_start("worker")
    finally:
        proceed.set()
        slow.release.set()
        for thread in threads:
            thread.join(20)
    assert not failures
    wait_until(lambda: not slow.harness._start_inflight or (
        slow.record is not None and slow.record.completed_start is not None), timeout=3)
    slow.client.reconcile()
    slow.release = None
    slow.finish()


@pytest.mark.parametrize("desired", [False, True], ids=["first", "desired"])
def test_a_late_process_whose_first_stop_fails_is_stopped_by_a_retry(slow, desired):
    if not desired:
        slow.use_worker()
    slow.client.start(slow.spec)
    if desired:
        slow.app.desired_state.upsert_harness(slow.spec)
    slow.exit()
    slow.release, launch, stops = Event(), slow.launch, []

    def launch_with_one_failing_stop(spec):
        process = launch(spec)
        stop = process.stop

        def stop_process():
            stops.append(process.running)
            if len(stops) == 1:
                raise OSError("injected stop failure")
            stop()

        process.stop = stop_process
        return process

    slow.launch = launch_with_one_failing_stop
    slow.now += 11.0
    admitted, proceed = _hold_the_admitted_restart(slow)

    def start():
        proceed.set()
        assert slow.held.wait(5)

    restart = Thread(target=slow.client.reconcile)
    restart.start()
    try:
        assert admitted.wait(5)
        asked = _after_the_early_check(slow, start)
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(slow.app, "worker")
        assert asked == [False] and failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
    finally:
        proceed.set()
        slow.release.set()
        restart.join(20)
    slow.release = None
    wait_until(lambda: stops or (slow.record is not None and slow.record.completed_start is not None), timeout=3)
    slow.client.reconcile()
    process = slow.launcher.launches[-1][2]
    assert process.running and slow.step() == "1" and slow.sentinel.is_file()
    slow.finish()
    assert stops == [True, True]


@pytest.mark.parametrize("kind", ["create", "resume"])
def test_the_deletion_does_not_launch_a_pending_start(slow, kind):
    operation = getattr(LifecycleOperation, kind)("pending-start", slow.app._lifecycle_spec(slow.spec))
    asked = _after_the_early_check(
        slow, lambda: slow.app._state_persistence.settled_journal.reserve(operation)
    )
    with pytest.raises(DaemonRequestError):
        destroy_agent(slow.app, "worker")
    assert asked == [False] and not slow.starts and not slow.launcher.launches
    assert slow.step() == "1" and slow.sentinel.is_file()
    slow.finish()


@pytest.mark.parametrize("desired", [False, True], ids=["first", "desired"])
def test_a_pending_start_that_times_out_in_the_deletion_keeps_the_folder(slow, desired):
    if desired:
        slow.app.desired_state.upsert_harness(slow.spec)
    slow.release, admitted, proceed, failures = Event(), Event(), Event(), []
    kept = []
    slow.monkeypatch.setattr(slow.harness, "_start_timeout_seconds", 0.2)
    ensure = slow.harness._on_ensure

    def held(*args, **kwargs):
        admitted.set()
        assert proceed.wait(20)
        return ensure(*args, **kwargs)

    def start():
        try:
            slow.managed_start("pending-start")
        except (DaemonRequestError, DomainCommandError) as error:
            failures.append(error.code)

    def launch():
        proceed.set()
        assert slow.held.wait(5)
        observer.start()

    def observe():
        wait_until(lambda: slow.record is None or not slow.record.starting, timeout=5)
        kept.append((slow.sentinel.is_file(), len(slow.harness._start_inflight) == 1 and slow.harness.has_inflight_start("worker")))
        slow.release.set()

    observer = Thread(target=observe)
    slow.monkeypatch.setattr(slow.harness, "_on_ensure", held)
    asked = _after_the_early_check(slow, launch)
    starter = Thread(target=start)
    starter.start()
    try:
        assert admitted.wait(5)
        with pytest.raises(DaemonRequestError) as refused:
            destroy_agent(slow.app, "worker")
    finally:
        proceed.set()
        slow.release.set()
        starter.join(20)
    observer.join(20)
    assert asked == [False] and kept == [(True, True)]
    assert failures == [refused.value.code]
    assert slow.step() == "1" and slow.sentinel.is_file()
    wait_until(lambda: not slow.harness._start_inflight, timeout=3)
    slow.release = None
    slow.finish()


@pytest.mark.parametrize("repeated_failure", [False, True], ids=["retry-succeeds", "retries-fail"])
def test_deletion_tracks_late_managed_start_until_stop_succeeds(slow, repeated_failure):
    manager = slow.app._lifecycle_manager
    engine = manager._effects_engine
    harness, launcher = slow.harness, slow.launcher
    slow.monkeypatch.setattr(engine, "_completion_timeout", 0.05)
    launched, return_process, allow_stop = Event(), Event(), Event()
    start, stop_attempts = launcher.start, []
    operation_id = "late-managed-start"

    def hold_start(spec):
        process = start(spec)
        stop = process.stop

        def stop_late_process():
            stop_attempts.append(None)
            if not allow_stop.is_set() and (repeated_failure or len(stop_attempts) == 1):
                raise OSError("injected stop failure")
            stop()

        process.stop = stop_late_process
        launched.set()
        assert return_process.wait(10)
        return process

    slow.monkeypatch.setattr(launcher, "start", hold_start)
    operation = LifecycleOperation.create(operation_id, slow.app._lifecycle_spec(slow.spec))
    try:
        manager.submit(operation)
        assert launched.wait(5)
        with engine._started_lock:
            engine._started[operation_id] = time.monotonic() - engine._operation_deadline - 1
        wait_until(lambda: bool(harness._lifecycle_ensure_failure_fences), timeout=5)
        return_process.set()
        wait_until(lambda: len(stop_attempts) >= 2, timeout=15)
        process = launcher.launches[-1][2]
        if repeated_failure:
            with pytest.raises(DaemonRequestError) as failure:
                destroy_agent(slow.app, "worker")
            assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
            assert process.running and slow.sentinel.is_file() and slow.step() == "1"
            assert harness.has_inflight_start("worker")
            return
        result = manager.wait(operation_id, timeout=5)
        assert result.error_code == "LIFECYCLE_OPERATION_TIMEOUT"
        assert not process.running and not slow.app._state_persistence.settled_journal.pending()
        assert slow.record is None and not slow.app.desired_state.load().harnesses
        assert len(stop_attempts) == 2
        slow.finish()
    finally:
        allow_stop.set()
        return_process.set()
        manager.wait(operation_id, timeout=15)
