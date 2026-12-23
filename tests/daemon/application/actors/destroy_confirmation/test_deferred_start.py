"""Deleting an Agent whose start waits for a dependency (#1903 together with #2237)."""

import time
from pathlib import Path
from threading import Event, Thread

import pytest

from mobe.core.app.composition.views import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyPending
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

KEY = "pi:helper"


class _Waiting:
    """One Agent with one member, and a launcher whose dependency is not ready."""

    def __init__(self, app, launcher, monkeypatch):
        self.app, self.launcher, self.monkeypatch = app, launcher, monkeypatch
        self.client, self.harness = app._harnesses, app._harnesses.actor
        self.now, self.ready, self.waits = 100.0, True, []
        self.waiting, self.release = Event(), None
        connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=None)
        monkeypatch.setattr(self.harness, "_automatic_restore_allowed", connector.automatic_restore_allowed)
        monkeypatch.setattr(self.harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
        monkeypatch.setattr(self.harness, "_clock", lambda: self.now)
        monkeypatch.setattr(self.harness, "_restart_backoff_seconds", 10.0)
        monkeypatch.setattr(launcher, "prepare_start", self.prepare_start, raising=False)
        app.handle("agent.create", {"name": "worker"})
        self.sentinel = Path(app.agents.resolve_workspace_path("worker")) / "retained"
        self.sentinel.touch()
        self.spec = HarnessLaunchSpec("pi", "worker", True, member="helper", cwd=app.test_workspace)

    def prepare_start(self, _spec, wait_seconds, *_):
        self.waits.append(wait_seconds)
        if self.release is not None:
            self.waiting.set()
            assert self.release.wait(20)
        if not self.ready:
            raise AgentSdkDependencyPending("still downloading", "start it again")
        return False

    @property
    def record(self):
        return self.harness._records.get(KEY)

    def managed_start(self, operation_id="managed-start"):
        self.app._run_lifecycle_operation(LifecycleOperation.create(operation_id, self.app._lifecycle_spec(self.spec)))

    def exit(self):
        self.launcher.launches[-1][2].stop()

        def exited():
            self.client.reconcile()
            return self.record.restart_after == self.now + 10.0

        wait_until(exited, timeout=3)

    def exit_and_restart(self):
        """The running process exits; its automatic restart returns and is not harvested."""

        self.exit()
        self.ready = False
        waits = len(self.waits)
        self.now += 11.0
        self.client.reconcile()
        wait_until(lambda: self.record.completed_start is not None, timeout=3)
        assert self.waits[waits:] == [0.0]
        assert isinstance(self.record.completed_start.error, AgentSdkDependencyPending)

    def defer(self, origin):
        if origin == "restart":
            self.managed_start()
            self.exit_and_restart()
            self.client.reconcile()
        else:
            waits = len(self.waits)
            self.ready = False
            if origin == "restore":
                self.app.desired_state.upsert_harness(self.spec)
                self.client.restore((self.spec,))
            elif origin == "explicit":
                with pytest.raises(DomainCommandError, match="still downloading") as failure:
                    self.client.start(self.spec)
                assert failure.value.code == "HARNESS_START_FAILED"
            else:
                self.app.desired_state.upsert_harness(self.spec)
                with pytest.raises(DaemonRequestError, match="still downloading") as failure:
                    self.managed_start()
                assert failure.value.code == "HARNESS_START_FAILED"
            assert len(self.waits) > waits
        assert self.record is not None and self.record.start_deferred
        assert self.record.process is None and not self.record.starting
        assert self.record.restart_after == self.now + 2.0
        assert not self.harness._start_inflight

    def nothing_starts(self):
        """The dependency is ready and every retry is due, yet nothing is launched."""

        self.ready = True
        launches, waits = len(self.launcher.launches), len(self.waits)
        for _ in range(4):
            self.now += 11.0
            self.client.reconcile()
            assert not self.harness._start_inflight
        assert (len(self.launcher.launches), len(self.waits)) == (launches, waits)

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
def waiting(real_rig, monkeypatch):
    return _Waiting(*real_rig, monkeypatch)


@pytest.mark.parametrize("origin", ["restart", "restore", "explicit", "kept"])
def test_a_deferred_start_ends_with_the_deletion(waiting, monkeypatch, origin):
    waiting.defer(origin)

    def interrupted(_agent):
        raise OSError("injected interruption")

    with monkeypatch.context() as fault:
        fault.setattr(waiting.app, "_settle_destroy_launches", interrupted)
        with pytest.raises(OSError, match="injected interruption"):
            destroy_agent(waiting.app, "worker")
    assert waiting.step() == "1" and waiting.record.start_deferred
    waiting.nothing_starts()
    assert waiting.sentinel.is_file()
    waiting.finish()


@pytest.mark.parametrize("outcome", ["deferred", "prepared"])
@pytest.mark.parametrize("desired", [False, True], ids=["first", "desired"])
@pytest.mark.parametrize("managed", [False, True], ids=["explicit", "managed"])
def test_deletion_waits_for_a_start_that_waits(waiting, managed, desired, outcome):
    if desired:
        waiting.app.desired_state.upsert_harness(waiting.spec)
    waiting.ready, waiting.release = outcome == "prepared", Event()
    failures = []

    def start():
        try:
            waiting.managed_start() if managed else waiting.client.start(waiting.spec)
        except (DaemonRequestError, DomainCommandError) as error:
            failures.append(error)

    starter = Thread(target=start)
    starter.start()
    try:
        assert waiting.waiting.wait(5)
        assert list(waiting.harness._start_inflight.values()) == ["worker"]
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(waiting.app, "worker")
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        assert waiting.step() == "1" and waiting.sentinel.is_file()
        assert list(waiting.harness._start_inflight.values()) == ["worker"]
    finally:
        waiting.release.set()
        starter.join(20)
    assert not starter.is_alive()
    if outcome == "deferred":
        assert waiting.waits
        failure, = failures
        assert failure.code == "HARNESS_START_FAILED"
        message = "start it again" if managed and not desired else "still downloading"
        assert message in str(failure)
    wait_until(lambda: not waiting.harness._start_inflight, timeout=3)
    waiting.release = None
    waiting.nothing_starts()
    waiting.finish()


@pytest.mark.parametrize("exit_first", [False, True], ids=["binding", "returned-restart"])
def test_a_record_kept_by_a_failed_stop_is_not_started_when_the_dependency_is_ready(waiting, exit_first):
    if exit_first:
        waiting.managed_start()
        waiting.exit_and_restart()
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(waiting.app, "worker")
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        waiting.client.reconcile()
    else:
        waiting.defer("kept")
        closes = []

        class Binding:
            def close(self):
                closes.append(self)
                if len(closes) < 4:
                    raise OSError("injected close failure")

        assert waiting.client.bind_liveness("pi", "helper", Binding())
        with pytest.raises(DaemonRequestError):
            destroy_agent(waiting.app, "worker")
        assert closes
    assert waiting.step() == "1" and waiting.sentinel.is_file()
    assert waiting.record.start_deferred and waiting.record.process is None
    assert not waiting.harness._start_inflight
    waiting.nothing_starts()
    waiting.finish()


def _after_the_early_check(waiting, action):
    """Run ``action`` once, directly after the deletion found no start in flight."""

    ask, asked = waiting.harness.has_inflight_start, []

    def answer(actor):
        result = ask(actor)
        if not asked:
            asked.append(result)
            action()
        return result

    waiting.monkeypatch.setattr(waiting.harness, "has_inflight_start", answer)
    return asked


@pytest.mark.parametrize(("phase", "desired"), [
    ("starting", False), ("starting", True), ("timed-out", False), ("timed-out", True), ("stopped", True),
])
@pytest.mark.parametrize("early", [True, False], ids=["before-check", "after-check"])
def test_a_restart_admitted_before_the_plan_keeps_the_folder(waiting, early, phase, desired):
    waiting.client.start(waiting.spec)
    if desired:
        waiting.app.desired_state.upsert_harness(waiting.spec)
    waiting.exit()
    waiting.release = Event()
    if phase == "timed-out":
        waiting.monkeypatch.setattr(waiting.harness, "_start_timeout_seconds", 0.2)
    waiting.now += 11.0
    allowed, admitted, proceed, failures = waiting.harness._automatic_restore_allowed, Event(), Event(), []

    def held(spec):
        answer = allowed(spec)
        admitted.set()
        assert proceed.wait(20)
        return answer

    waiting.monkeypatch.setattr(waiting.harness, "_automatic_restore_allowed", held)

    def stop():
        try:
            waiting.app._run_lifecycle_operation(
                LifecycleOperation.deactivate("ordinary-stop", waiting.app._lifecycle_spec(waiting.spec))
            )
        except DaemonRequestError as error:
            failures.append(error.code)

    threads = [Thread(target=waiting.client.reconcile)]
    if phase == "stopped":
        threads.append(Thread(target=stop))

    def start():
        proceed.set()
        assert waiting.waiting.wait(5)
        if phase == "timed-out":
            wait_until(lambda: not waiting.record.starting, timeout=3)
        if phase == "stopped":
            wait_until(lambda: waiting.record is None, timeout=5)

    threads[0].start()
    try:
        assert admitted.wait(5)
        if phase == "stopped":
            threads[1].start()
            wait_until(lambda: waiting.app._state_persistence.settled_journal.pending(), timeout=3)
        if early:
            settle = waiting.app._settle_destroy_launches
            waiting.monkeypatch.setattr(
                waiting.app, "_settle_destroy_launches", lambda agent: (start(), settle(agent))[1]
            )
        else:
            asked = _after_the_early_check(waiting, start)
        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(waiting.app, "worker")
        assert early or asked == [False]
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        assert waiting.step() == "1" and waiting.sentinel.is_file()
        assert list(waiting.harness._start_inflight.values()) == ["worker"]
    finally:
        proceed.set()
        waiting.release.set()
        for thread in threads:
            thread.join(20)
    assert not failures
    wait_until(lambda: not waiting.harness._start_inflight or (
        waiting.record is not None and waiting.record.completed_start is not None), timeout=3)
    waiting.client.reconcile()
    waiting.release = None
    waiting.finish()


@pytest.mark.parametrize("kind", ["create", "resume"])
def test_the_deletion_does_not_launch_a_pending_start(waiting, kind):
    operation = getattr(LifecycleOperation, kind)("pending-start", waiting.app._lifecycle_spec(waiting.spec))
    asked = _after_the_early_check(
        waiting, lambda: waiting.app._state_persistence.settled_journal.reserve(operation)
    )
    with pytest.raises(DaemonRequestError):
        destroy_agent(waiting.app, "worker")
    assert asked == [False] and not waiting.waits and not waiting.launcher.launches
    assert waiting.step() == "1" and waiting.sentinel.is_file()
    waiting.finish()


@pytest.mark.parametrize("desired", [False, True], ids=["first", "desired"])
def test_a_pending_start_that_times_out_in_the_deletion_keeps_the_folder(waiting, desired):
    if desired:
        waiting.app.desired_state.upsert_harness(waiting.spec)
    waiting.release, admitted, proceed, failures = Event(), Event(), Event(), []
    kept = []
    waiting.monkeypatch.setattr(waiting.harness, "_start_timeout_seconds", 0.2)
    ensure = waiting.harness._on_ensure

    def held(*args, **kwargs):
        admitted.set()
        assert proceed.wait(20)
        return ensure(*args, **kwargs)

    def start():
        try:
            waiting.managed_start("pending-start")
        except (DaemonRequestError, DomainCommandError) as error:
            failures.append(error.code)

    def launch():
        proceed.set()
        assert waiting.waiting.wait(5)
        observer.start()

    def observe():
        wait_until(lambda: waiting.record is None or not waiting.record.starting, timeout=5)
        kept.append((waiting.sentinel.is_file(), list(waiting.harness._start_inflight.values())))
        waiting.release.set()

    observer = Thread(target=observe)
    waiting.monkeypatch.setattr(waiting.harness, "_on_ensure", held)
    asked = _after_the_early_check(waiting, launch)
    starter = Thread(target=start)
    starter.start()
    try:
        assert admitted.wait(5)
        with pytest.raises(DaemonRequestError) as refused:
            destroy_agent(waiting.app, "worker")
    finally:
        proceed.set()
        waiting.release.set()
        starter.join(20)
    observer.join(20)
    assert asked == [False] and kept == [(True, ["worker"])]
    assert failures == [refused.value.code]
    assert waiting.step() == "1" and waiting.sentinel.is_file()
    wait_until(lambda: not waiting.harness._start_inflight, timeout=3)
    waiting.release = None
    waiting.finish()


@pytest.mark.parametrize("repeated_failure", [False, True], ids=["retry-succeeds", "retries-fail"])
def test_deletion_tracks_late_managed_start_until_stop_succeeds(waiting, repeated_failure):
    manager = waiting.app._lifecycle_manager
    engine = manager._effects_engine
    harness, launcher = waiting.harness, waiting.launcher
    waiting.monkeypatch.setattr(engine, "_completion_timeout", 0.05)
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

    waiting.monkeypatch.setattr(launcher, "start", hold_start)
    operation = LifecycleOperation.create(operation_id, waiting.app._lifecycle_spec(waiting.spec))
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
                destroy_agent(waiting.app, "worker")
            assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
            assert process.running and waiting.sentinel.is_file() and waiting.step() == "1"
            assert harness.has_inflight_start("worker")
            return
        result = manager.wait(operation_id, timeout=5)
        assert result.error_code == "LIFECYCLE_OPERATION_TIMEOUT"
        assert not process.running and not waiting.app._state_persistence.settled_journal.pending()
        assert waiting.record is None and not waiting.app.desired_state.load().harnesses
        assert len(stop_attempts) == 2
        waiting.finish()
    finally:
        allow_stop.set()
        return_process.set()
        manager.wait(operation_id, timeout=15)
