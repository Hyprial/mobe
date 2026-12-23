"""An Agent waits for its SDK download instead of failing (#2237)."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from mobe.core.edge.adapters.harness.agent_sdk.interface import (
    AgentSdkDependency,
    AgentSdkDependencyPending,
)
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.actor.facade import HarnessRuntimeFacade
from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    RemoveHarnessCommand,
)
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.agent_sdk.dependency.support import (
    FakeUv,
    Worker,
    build_launcher,
    build_runtime,
    claude,
    process_is_gone,
    states,
    wait_for,
)
from tests.daemon.lifecycle.lifecycle.ports.support import _Events, _Process, _request


def _ignore_log(*_args: object, **_fields: object) -> None:
    return None


@pytest.fixture(name="uv")
def _uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeUv:
    return FakeUv(tmp_path, monkeypatch)


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> DesiredStateStore:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    for name in ("first", "second"):
        store.upsert_harness(claude(name))
    return store


def _rows(runtime: ManagedHarnessRuntime) -> dict[str, dict[str, object]]:
    return {str(row["name"]): row for row in runtime.status()}


def _reconciled(runtime: ManagedHarnessRuntime, count: int):
    def check() -> bool:
        runtime.reconcile()
        return sum(bool(row["running"]) for row in runtime.status()) == count

    return check


def _stored_as_running(runtime: ManagedHarnessRuntime, store: DesiredStateStore):
    def check() -> bool:
        runtime.reconcile()
        return set(states(store).values()) == {"running"}

    return check


def test_restored_agents_outlast_a_download_longer_than_the_start_timeout(
    uv: FakeUv, store: DesiredStateStore
) -> None:
    workers: list[Worker] = []
    start_timeout = 3.0
    runtime = build_runtime(
        uv, store, workers, start_timeout_seconds=start_timeout,
        agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log),
    )
    try:
        summary = runtime.restore(tuple(store.load().harnesses))
        assert (summary.attempted, summary.failed, summary.deferred) == (2, 0, 2)
        assert {report.verdict for report in runtime.drain_readiness_reports()} == {"deferred"}
        for row in _rows(runtime).values():
            assert row["state"] == "retrying"
            assert "正在下载依赖 claude-agent-sdk" in row["error"]

        downloading_until = time.monotonic() + start_timeout + 0.5
        while time.monotonic() < downloading_until:
            runtime.reconcile()
            time.sleep(0.05)
        assert workers == []
        assert states(store) == {"first": "failed", "second": "failed"}
        uv.finish_downloads()
        wait_for(_reconciled(runtime, 2), "both agents")

        assert len(uv.downloads()) == 1
        wait_for(_stored_as_running(runtime, store), "the wish to run them")
        assert runtime.drain_failed_events() == ()
        assert {report.verdict for report in runtime.drain_readiness_reports()} == {"ready"}
        assert not any(row.get("error") or row.get("state") for row in _rows(runtime).values())
        assert len(workers) == 2
    finally:
        runtime.stop(5.0)


def test_a_stuck_check_holds_up_neither_the_restore_nor_another_agent(
    uv: FakeUv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv.fill_cache()
    uv.hold_checks()
    store = DesiredStateStore(tmp_path / "desired-state.json")
    names = [f"agent-{index}" for index in range(5)]
    for name in names:
        store.upsert_harness(claude(name))
    workers: list[Worker] = []
    limit = 1.0
    runtime = build_runtime(
        uv, store, workers, start_timeout_seconds=20.0,
        agent_sdk_dependency=AgentSdkDependency(
            uv.cache, log=_ignore_log, automatic_check_wait_seconds=limit
        ),
    )
    launch = runtime._launcher.start_with_observer
    other = _Process()

    def start(spec: HarnessLaunchSpec, on_created):
        return other if spec.harness == "codex" else launch(spec, on_created)

    monkeypatch.setattr(runtime._launcher, "start_with_observer", start)
    try:
        started = time.monotonic()
        summary = runtime.restore(tuple(store.load().harnesses))
        assert time.monotonic() - started < limit + 1.0
        assert (summary.attempted, summary.failed, summary.deferred) == (5, 0, 5)
        assert all("正在检查依赖" in str(row["error"]) for row in _rows(runtime).values())

        started = time.monotonic()
        assert runtime.start(HarnessLaunchSpec("codex", "other", True))
        assert time.monotonic() - started < 1.0
        assert workers == []

        uv.release_checks()
        wait_for(_reconciled(runtime, 6), "every agent")
        assert uv.downloads() == []
        assert len(uv.preparations(offline=True)) == 1
        assert {states(store)[name] for name in names} == {"running"}
    finally:
        runtime.stop(5.0)


def test_downloads_hold_two_starts_and_leave_room_for_another_agent(
    uv: FakeUv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    names = [f"agent-{index}" for index in range(4)]
    for name in names:
        store.upsert_harness(claude(name))
    workers: list[Worker] = []
    start_timeout = 6.0
    runtime = build_runtime(
        uv, store, workers, start_timeout_seconds=start_timeout,
        agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log),
    )
    launch = runtime._launcher.start_with_observer
    launched: list[float] = []

    def start(spec: HarnessLaunchSpec, on_created):
        if spec.harness != "codex":
            return launch(spec, on_created)
        launched.append(time.monotonic())
        time.sleep(start_timeout * 0.75)
        return _Process()

    monkeypatch.setattr(runtime._launcher, "start_with_observer", start)
    answers: list[tuple[float, str]] = []

    def start_claude(name: str) -> None:
        begun = time.monotonic()
        try:
            runtime.start(claude(name))
        except RuntimeError as error:
            answers.append((time.monotonic() - begun, str(error)))

    try:
        runtime.restore(tuple(store.load().harnesses))
        callers = [threading.Thread(target=start_claude, args=(name,)) for name in names]
        for caller in callers:
            caller.start()
        wait_for(lambda: len(answers) == 2, "the two starts that do not wait")
        begun = time.monotonic()
        assert runtime.start(HarnessLaunchSpec("codex", "other", True))
        assert launched[0] - begun < 1.0
        for caller in callers:
            caller.join(20.0)

        waits = sorted(seconds for seconds, _text in answers)
        assert waits[1] < 1.5 and waits[2] >= start_timeout * 5 / 6 - 0.1
        assert all("正在下载依赖" in text and "完成后自动启动" in text for _, text in answers)
        assert workers == []
        uv.finish_downloads()
        wait_for(_reconciled(runtime, 5), "every agent")
        assert len(uv.downloads()) == 1
        wait_for(_stored_as_running(runtime, store), "the wish to run them")
        assert len(workers) == 4
    finally:
        runtime.stop(5.0)


def test_a_ready_cache_restores_in_one_attempt(uv: FakeUv, store: DesiredStateStore) -> None:
    uv.fill_cache()
    workers: list[Worker] = []
    runtime = build_runtime(
        uv, store, workers, start_timeout_seconds=20.0,
        agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log),
    )
    try:
        summary = runtime.restore(tuple(store.load().harnesses))
        assert (summary.attempted, summary.failed, summary.deferred) == (2, 0, 0)
        assert len(workers) == 2
    finally:
        runtime.stop(5.0)


def test_agents_recover_after_a_failed_download(uv: FakeUv, store: DesiredStateStore) -> None:
    workers: list[Worker] = []
    pauses_passed = 0.0
    runtime = build_runtime(
        uv, store, workers, start_timeout_seconds=10.0,
        agent_sdk_dependency=AgentSdkDependency(
            uv.cache, log=_ignore_log, clock=lambda: time.monotonic() + pauses_passed
        ),
    )
    uv.finish_downloads(broken=True)
    try:
        runtime.restore(tuple(store.load().harnesses))

        def shows_reason() -> bool:
            runtime.reconcile()
            return all("网络错误" in str(row["error"]) for row in _rows(runtime).values())

        wait_for(shows_reason, "the download failure in the status")
        assert {row["state"] for row in _rows(runtime).values()} == {"retrying"}
        assert states(store) == {"first": "failed", "second": "failed"}

        uv.finish_downloads()
        pauses_passed = 60.0
        wait_for(_reconciled(runtime, 2), "both agents")
        wait_for(_stored_as_running(runtime, store), "the wish to run them")
        assert len(uv.downloads()) == 2
        assert runtime.drain_failed_events() == ()
    finally:
        runtime.stop(5.0)


def test_runtime_stop_ends_the_download_and_the_waiting_start(uv: FakeUv) -> None:
    runtime = build_runtime(
        uv, None, [], start_timeout_seconds=60.0,
        agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log),
    )
    errors: list[BaseException] = []

    def start() -> None:
        try:
            runtime.start(claude("first"))
        except BaseException as error:  # noqa: BLE001 - recorded for the assertion
            errors.append(error)

    caller = threading.Thread(target=start)
    caller.start()
    wait_for(uv.downloads, "the download")
    started = time.monotonic()
    runtime.stop(5.0)
    assert time.monotonic() - started < 5.0
    assert runtime.drain_complete
    caller.join(5.0)
    assert not caller.is_alive() and len(errors) == 1
    [child] = uv.downloads()
    assert process_is_gone(child)


def test_another_restore_failure_still_gets_one_attempt(
    uv: FakeUv, store: DesiredStateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv.fill_cache()
    attempts: list[str] = []

    def refuse(spec: HarnessLaunchSpec) -> Worker:
        attempts.append(spec.name)
        raise RuntimeError("credentials are missing")

    runtime = build_runtime(
        uv, store, [], start_timeout_seconds=10.0,
        agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log),
    )
    monkeypatch.setattr(runtime._launcher, "_agent_sdk_factory", refuse)
    try:
        summary = runtime.restore(tuple(store.load().harnesses))
        for _ in range(5):
            runtime.reconcile()
        assert (summary.failed, summary.deferred) == (2, 0)
        assert sorted(attempts) == ["first", "second"]
        assert states(store) == {"first": "failed", "second": "failed"}
        assert sorted(runtime.drain_failed_events()) == ["claude:first", "claude:second"]
    finally:
        runtime.stop(5.0)


class _WaitingLauncher:
    """Defers every start until ``ready``; an explicit start may wait for it."""

    def __init__(self) -> None:
        self.ready = threading.Event()
        self.waits: list[float] = []
        self.launch_seconds = 0.0
        self.starts = 0
        self.processes: list[_Process] = []
        self.most_running = 0

    def prepare_start(
        self, _spec: HarnessLaunchSpec, wait_seconds: float, _before_download: object
    ) -> bool:
        self.waits.append(wait_seconds)
        if self.ready.is_set():
            return False
        if self.ready.wait(wait_seconds):
            return True
        raise AgentSdkDependencyPending("still downloading", "start it again")

    def start(self, _spec: HarnessLaunchSpec) -> _Process:
        self.starts += 1
        time.sleep(self.launch_seconds)
        self.processes.append(_Process())
        self.most_running = max(self.most_running, self.running())
        return self.processes[-1]

    def running(self) -> int:
        return sum(process.running for process in self.processes)


def _managed(launcher: _WaitingLauncher, clock, **options: object) -> ManagedHarnessRuntime:
    return ManagedHarnessRuntime(launcher, clock=clock, **options)


def test_shutdown_ends_the_process_an_automatic_start_just_launched(
    store: DesiredStateStore,
) -> None:
    launcher, clock = _WaitingLauncher(), _ManualClock()
    runtime = _managed(launcher, clock, desired_state=store)
    runtime.restore(tuple(store.load().harnesses))
    launcher.ready.set()
    clock.now = 10.0
    runtime.reconcile()
    records = runtime._actor._records.values()
    wait_for(lambda: all(record.completed_start for record in records), "the automatic starts")
    assert launcher.running() == 2
    runtime.stop(5.0)
    assert launcher.running() == 0


class _ManualClock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("failure_budget", [0, 1])
def test_waiting_is_never_counted_as_failure(
    store: DesiredStateStore, failure_budget: int
) -> None:
    launcher, clock = _WaitingLauncher(), _ManualClock()
    runtime = _managed(launcher, clock, desired_state=store, failure_budget=failure_budget)
    try:
        runtime.restore(tuple(store.load().harnesses))

        def attempted_often() -> bool:
            clock.now += 2.0
            runtime.reconcile()
            return len(launcher.waits) >= 12

        wait_for(attempted_often, "repeated attempts")
        assert set(launcher.waits) == {0.0}
        assert launcher.starts == 0
        assert runtime.drain_failed_events() == ()
        assert states(store) == {"first": "running", "second": "running"}
    finally:
        runtime.stop(5.0)


def test_retries_wait_two_seconds(store: DesiredStateStore) -> None:
    launcher, clock = _WaitingLauncher(), _ManualClock()
    runtime = _managed(launcher, clock, desired_state=store)
    try:
        runtime.restore(tuple(store.load().harnesses))
        clock.now = 1.9
        for _ in range(5):
            runtime.reconcile()
        assert len(launcher.waits) == 2
    finally:
        runtime.stop(5.0)


def test_explicit_stop_while_waiting_ends_the_retries(store: DesiredStateStore) -> None:
    launcher, clock = _WaitingLauncher(), _ManualClock()
    runtime = _managed(launcher, clock, desired_state=store)
    try:
        runtime.restore(tuple(store.load().harnesses))
        assert runtime.remove("claude", "first")
        launcher.ready.set()
        clock.now = 10.0
        wait_for(_reconciled(runtime, 1), "the agent that was not stopped")
        for _ in range(5):
            clock.now += 10.0
            runtime.reconcile()
        assert launcher.starts == 1
        assert set(_rows(runtime)) == {"second"}
    finally:
        runtime.stop(5.0)


def test_the_start_timer_begins_after_the_wait() -> None:
    launcher = _WaitingLauncher()
    launcher.launch_seconds = 1.4
    runtime = _managed(launcher, time.monotonic, start_timeout_seconds=2.0)
    release = threading.Timer(1.2, launcher.ready.set)
    release.start()
    try:
        assert runtime.start(claude("first"))
        assert launcher.waits == [pytest.approx(2.0 * 5 / 6)]
        assert _rows(runtime)["first"]["running"]
    finally:
        release.cancel()
        runtime.stop(5.0)


def test_stop_never_waits_longer_than_its_caller_allows(store: DesiredStateStore) -> None:
    launcher = _WaitingLauncher()
    allowed: list[float] = []

    def close_preparation(timeout: float) -> None:
        allowed.append(timeout)
        time.sleep(timeout)

    launcher.close_preparation = close_preparation
    runtime = _managed(launcher, time.monotonic, desired_state=store)
    started = time.monotonic()
    runtime.stop(0.5)
    elapsed = time.monotonic() - started
    launcher.close_preparation = lambda _timeout: None
    runtime.stop(5.0)

    assert allowed[0] <= 0.5 and sum(allowed) <= 0.6
    assert elapsed < 1.5


def _lifecycle_actor(
    launcher: object, store: DesiredStateStore, clock, *, start_timeout_seconds: float = 1.0
):
    events = _Events()
    actor = HarnessRuntimeActor(
        launcher, event_sink=events, desired_state=store, clock=clock,
        start_timeout_seconds=start_timeout_seconds, failure_budget=3,
        actor_host_fallback=standalone_actor_host_registry,
        desired_state_io_factory=DesiredStateIoPort,
        orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process,
    )
    return actor, events


def _ensure(actor: HarnessRuntimeActor, operation: str, spec: HarnessLaunchSpec):
    request = _request(operation, 0, None)
    projection = HarnessLaunchProjection(
        spec.harness, spec.name, spec.headless, cwd=spec.cwd, model=spec.model
    )
    request = _request(operation, 0, EnsureHarnessCommand(request.correlation_id, projection))
    actor.submit(request)
    return request.correlation_id


def _remove(actor: HarnessRuntimeActor, operation: str, name: str) -> str:
    request = _request(operation, 0, None)
    command = RemoveHarnessCommand(request.correlation_id, "claude", name)
    actor.submit(_request(operation, 0, command))
    return request.correlation_id


def _replaced_during_a_download(uv: FakeUv, tmp_path: Path, workers: list[Worker]):
    """An Agent restarted with another model after its SDK cache was deleted."""

    uv.fill_cache()
    store = DesiredStateStore(tmp_path / "desired-state.json")
    launcher = build_launcher(
        uv, workers, agent_sdk_dependency=AgentSdkDependency(uv.cache, log=_ignore_log)
    )
    actor, events = _lifecycle_actor(launcher, store, time.monotonic)
    facade = HarnessRuntimeFacade(actor)
    events.wait(_ensure(actor, "start", claude("first")), 20.0)
    assert [worker.running for worker in workers] == [True]
    uv.delete_cache()
    failure = events.wait_failed(
        _ensure(actor, "change", replace(claude("first"), model="opus")), 20.0
    )
    assert "正在下载依赖" in failure.detail
    return actor, events, facade, store


def test_a_replaced_agent_keeps_its_process_until_its_sdk_is_downloaded(
    uv: FakeUv, tmp_path: Path
) -> None:
    workers: list[Worker] = []
    actor, events, facade, store = _replaced_during_a_download(uv, tmp_path, workers)

    def assert_old_worker_runs() -> None:
        assert [worker.running for worker in workers] == [True]
        assert states(store) == {"first": "running"}
        [row] = facade.status()
        assert row["running"]
        assert not (row.get("state") or row.get("error") or row.get("starting"))

    try:
        assert_old_worker_runs()
        uv.finish_downloads()
        wait_for(lambda: (uv.cache / "sdk").exists(), "the download")
        until = time.monotonic() + 3.0
        while time.monotonic() < until:
            facade.reconcile()
            time.sleep(0.05)
        assert_old_worker_runs()

        events.wait(_ensure(actor, "again", replace(claude("first"), model="opus")), 20.0)
        assert [worker.running for worker in workers] == [False, True]
        assert [worker.others_running for worker in workers] == [0, 0]
        assert [worker.spec.model for worker in workers] == [None, "opus"]
    finally:
        for worker in workers:
            worker.stop()
        assert actor.close_runtime(5.0)


def test_an_agent_stopped_while_its_replacement_downloads_stays_stopped(
    uv: FakeUv, tmp_path: Path
) -> None:
    workers: list[Worker] = []
    actor, events, facade, store = _replaced_during_a_download(uv, tmp_path, workers)
    try:
        events.wait(_remove(actor, "stop", "first"), 20.0)
        assert [worker.running for worker in workers] == [False]
        uv.finish_downloads()
        wait_for(lambda: (uv.cache / "sdk").exists(), "the download")
        until = time.monotonic() + 3.0
        while time.monotonic() < until:
            facade.reconcile()
            time.sleep(0.05)
        assert len(workers) == 1
        assert states(store) == {} and facade.status() == ()
    finally:
        for worker in workers:
            worker.stop()
        assert actor.close_runtime(5.0)


def test_nothing_is_launched_when_the_old_process_does_not_stop() -> None:
    launcher = _WaitingLauncher()
    launcher.ready.set()
    old = _Process(stop_failures=1)
    launched: list[HarnessLaunchSpec] = []
    launcher.start = lambda spec: (launched.append(spec), old)[1]
    runtime = _managed(launcher, _ManualClock(), start_timeout_seconds=1.0)
    try:
        assert runtime.start(claude("first"))
        with pytest.raises(RuntimeError, match="injected stop failure"):
            runtime.start(replace(claude("first"), model="opus"))
        assert old.stop_calls == 1
        assert launched == [claude("first")]
    finally:
        runtime.stop(5.0)


def test_a_missing_directory_is_reported_before_the_old_process_is_stopped(
    tmp_path: Path,
) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    launcher = _WaitingLauncher()
    launcher.ready.set()
    old = _Process()
    launcher.start = lambda _spec: old
    actor, events = _lifecycle_actor(launcher, store, time.monotonic)
    try:
        events.wait(_ensure(actor, "start", claude("first")), 20.0)
        failure = events.wait_failed(
            _ensure(actor, "change", replace(claude("first"), cwd=str(tmp_path / "gone"))), 20.0
        )
        assert "does not exist" in failure.detail
        assert old.stop_calls == 0
    finally:
        assert actor.close_runtime(5.0)


def _automatic_start_not_yet_harvested(
    launcher: _WaitingLauncher, store: DesiredStateStore, clock: _ManualClock, *, ready: bool
):
    """An automatic start that has finished, before the tick that settles it."""

    actor, events = _lifecycle_actor(launcher, store, clock)
    facade = HarnessRuntimeFacade(actor)
    facade.restore((claude("first"),))
    if ready:
        launcher.ready.set()
    clock.now += 10.0
    facade.reconcile()
    wait_for(
        lambda: actor._records["claude:first"].completed_start is not None, "the automatic start"
    )
    return actor, events, facade


def test_a_manual_start_is_answered_although_an_automatic_one_just_ended(
    tmp_path: Path,
) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(claude("first"))
    launcher, clock = _WaitingLauncher(), _ManualClock()
    actor, events, facade = _automatic_start_not_yet_harvested(
        launcher, store, clock, ready=False
    )
    try:
        correlation = _ensure(actor, "again", claude("first"))
        wait_for(lambda: len(launcher.waits) == 3, "the manual start")
        for _ in range(3):
            clock.now += 10.0
            facade.reconcile()
        launcher.ready.set()
        events.wait(correlation, 20.0)
        assert launcher.starts == 1
        assert facade.status()[0]["running"]
    finally:
        assert actor.close_runtime(5.0)


@pytest.mark.parametrize("model", [None, "opus"])
def test_a_manual_start_takes_over_the_process_an_automatic_one_just_launched(
    tmp_path: Path, model: str | None
) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(claude("first"))
    launcher, clock = _WaitingLauncher(), _ManualClock()
    actor, events, facade = _automatic_start_not_yet_harvested(
        launcher, store, clock, ready=True
    )
    try:
        events.wait(_ensure(actor, "again", replace(claude("first"), model=model)), 20.0)
        for _ in range(3):
            clock.now += 10.0
            facade.reconcile()
        assert launcher.running() == launcher.most_running == 1
        assert launcher.starts == (1 if model is None else 2)
        assert facade.status()[0]["running"]
    finally:
        assert actor.close_runtime(5.0)


def test_a_stop_also_ends_the_process_an_automatic_start_just_launched(tmp_path: Path) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(claude("first"))
    launcher, clock = _WaitingLauncher(), _ManualClock()
    actor, events, facade = _automatic_start_not_yet_harvested(
        launcher, store, clock, ready=True
    )
    try:
        assert launcher.running() == 1
        events.wait(_remove(actor, "stop", "first"), 20.0)
        assert launcher.running() == 0
        clock.now += 10.0
        facade.reconcile()
        assert launcher.running() == 0 and facade.status() == ()
    finally:
        assert actor.close_runtime(5.0)


def test_lifecycle_start_of_a_wanted_agent_answers_once_and_keeps_waiting(
    tmp_path: Path,
) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(claude("first"))
    launcher, clock = _WaitingLauncher(), _ManualClock()
    actor, events = _lifecycle_actor(launcher, store, clock)
    facade = HarnessRuntimeFacade(actor)
    try:
        facade.restore(tuple(store.load().harnesses))
        failure = events.wait_failed(_ensure(actor, "again", claude("first")), 20.0)
        assert (failure.code, failure.detail) == ("HARNESS_START_FAILED", "still downloading")
        assert launcher.waits == [0.0, pytest.approx(5 / 6)]
        assert states(store) == {"first": "running"}

        launcher.ready.set()
        clock.now = 10.0
        wait_for(lambda: (facade.reconcile(), launcher.starts)[1] == 1, "the automatic start")
        wait_for(
            lambda: (facade.reconcile(), facade.status()[0]["running"])[1], "the running agent"
        )
    finally:
        assert actor.close_runtime(5.0)


def test_first_lifecycle_start_that_only_waited_leaves_no_intent(tmp_path: Path) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    launcher, clock = _WaitingLauncher(), _ManualClock()
    actor, events = _lifecycle_actor(launcher, store, clock)
    facade = HarnessRuntimeFacade(actor)
    try:
        failure = events.wait_failed(_ensure(actor, "first", claude("first")), 20.0)
        assert failure.detail == "start it again"
        launcher.ready.set()
        clock.now = 10.0
        for _ in range(5):
            facade.reconcile()
        assert launcher.starts == 0
        assert states(store) == {}
        assert facade.status() == ()
    finally:
        assert actor.close_runtime(5.0)
