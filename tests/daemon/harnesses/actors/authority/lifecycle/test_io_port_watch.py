from __future__ import annotations

import threading
import time

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.processes.orphan.previous import FORCE_SECONDS, STOP_SECONDS
from mobe.core.app.processes.orphan_processes import OrphanProcessRegistry
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.runtime.harness.actor import ProcessIoPort
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.core.runtime.harness.runtime.ports import StopHarnessesCommand
from mobe.kernel import (
    LIFECYCLE_OPERATION_DEADLINE_SECONDS, START_TIMEOUT_SECONDS_DEFAULT, HarnessLaunchSpec, ProcessLiveness,
    ProcessLivenessState,
)
from mobe.kernel.impl.contracts.ports import PortAdmission

from tests.support.members.fake_programs import fake_programs as fake_programs

from ..support import _wait_for


def _spec(name: str = "worker", harness: str = "jev") -> HarnessLaunchSpec:
    """By default a background worker: only its process is recorded while it is launched."""

    return HarnessLaunchSpec(harness, name)


class _WatchedProcess:
    def __init__(self, pid: int | None = None) -> None:
        self.pid: int | None = pid
        self.running = True

    def liveness(self) -> ProcessLiveness:
        return ProcessLiveness(
            ProcessLivenessState.UNKNOWN,
            observed=False,
            pid=self.pid,
        )

    def stop(self) -> None:
        self.running = False


class _CountingCustody:
    def __init__(self) -> None:
        self.starts = 0
        self.refreshes = 0
        self.closed = False
        self.refreshed = threading.Event()

    def observe_start(self, *_args, **_kwargs) -> str:
        self.starts += 1
        return "watched"

    def end_previous(self, *_args, **_kwargs) -> tuple[str, ...]:
        return ()

    def refresh_active_pid(self, *_args, **_kwargs) -> None:
        self.refreshes += 1
        self.refreshed.set()

    def close(self, _timeout: float) -> bool:
        self.closed = True
        return True


class _ObservedLauncher:
    def __init__(self, process: _WatchedProcess, created: threading.Event, release: threading.Event) -> None:
        self.process = process
        self.created = created
        self.release = release

    def start_with_observer(self, _spec: HarnessLaunchSpec, observer) -> _WatchedProcess:
        observer(self.process)
        self.created.set()
        assert self.release.wait(2.0)
        return self.process


class _RuntimeProcess:
    def __init__(self) -> None:
        self.running = True
        self.pid: int | None = None
        self.last_error = "x"

    def liveness(self) -> ProcessLiveness:
        return ProcessLiveness(
            ProcessLivenessState.ALIVE if self.running else ProcessLivenessState.DEAD,
            observed=False,
            pid=self.pid,
        )

    def stop(self) -> None:
        self.running = False


class _InFlightLauncher:
    def __init__(self) -> None:
        self.processes: list[_RuntimeProcess] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def start(self, _spec: HarnessLaunchSpec) -> _RuntimeProcess:
        process = _RuntimeProcess()
        self.processes.append(process)
        if len(self.processes) > 1:
            self.entered.set()
            if not self.release.wait(5.0):
                raise AssertionError("in-flight launch was not released")
        self.finished.set()
        return process


def _watched_port(launcher, custody, actor_host, identity_reader):
    port = ProcessIoPort(
        launcher,
        emit=lambda event: (PortAdmission.ACCEPTED, 0),
        delivery_failed=lambda event, error: None,
        generation_reader=lambda: 0,
        identity_reader=identity_reader,
        orphan_processes=custody,
        process_owner_factory=own_process,
        actor_host=actor_host,
    )
    port._handoff = lambda completion, receipt: True
    return port


def test_ending_the_previous_program_counts_against_the_start_limit(actor_host):  # type: ignore[no-untyped-def]
    """The longest wait and the launch share the start limit, and the operation around them outlasts it."""

    order: list[str] = []
    launched = threading.Event()

    class Custody(_CountingCustody):
        def end_previous(self, *_args, **_kwargs) -> tuple[str, ...]:
            order.append("previous program")
            return ()

    class Launcher:
        def start(self, _spec: HarnessLaunchSpec) -> _WatchedProcess:
            order.append("launch")
            launched.set()
            return _WatchedProcess()

    port = _watched_port(Launcher(), Custody(), actor_host, lambda _pid: "marker")
    try:
        port.start("start", "claude:worker", 1, 1, _spec("worker"), begun=lambda: order.append("start limit"))
        assert launched.wait(5.0)
    finally:
        port.close(time.monotonic() + 2.0)
    assert order == ["start limit", "previous program", "launch"]
    assert STOP_SECONDS + FORCE_SECONDS == 10.0
    assert STOP_SECONDS + FORCE_SECONDS < START_TIMEOUT_SECONDS_DEFAULT < LIFECYCLE_OPERATION_DEADLINE_SECONDS


def _real_registry_port(tmp_path, launcher, actor_host, identity_reader, completions):
    registry = OrphanProcessRegistry(
        tmp_path / "orphans.json",
        identity_reader=identity_reader,
        cleanup_async=False,
    )
    port = ProcessIoPort(
        launcher,
        emit=lambda event: (PortAdmission.ACCEPTED, 0),
        delivery_failed=lambda event, error: None,
        generation_reader=lambda: 0,
        identity_reader=identity_reader,
        orphan_processes=registry,
        process_owner_factory=own_process,
        actor_host=actor_host,
    )
    port._handoff = lambda completion, receipt: completions.append(completion) or True
    return port, registry


def _assert_final_identity(port, registry, completions, pid, marker):
    _wait_for(lambda: port.in_flight == 0, timeout=2.0)
    assert len(completions) == 1
    assert completions[0].pid == pid
    assert completions[0].identity_marker == marker
    candidates = registry.final_cleanup_candidates()
    assert len(candidates) == 1
    assert candidates[0][1].pid == pid
    assert candidates[0][1].marker == marker


@pytest.mark.parametrize("fail_at", [1, 2])
def test_custody_observer_failure_stops_the_worker_and_preserves_the_error(actor_host, fail_at):
    failure = RuntimeError("custody rejected the launch")

    class RejectingCustody(_CountingCustody):
        def observe_start(self, *_args, **_kwargs) -> str:
            self.starts += 1
            if self.starts == fail_at:
                raise failure
            if fail_at == 1:
                raise RuntimeError("custody still unavailable")
            return "watched"

    class ReadyProcess(_WatchedProcess):
        def wait_ready(self, *, timeout) -> bool:
            return True

    process = ReadyProcess(44001)
    launcher = HarnessLauncher(
        python_worker_factory=lambda _spec: process,
        python_delivery_gate=python_worker_delivery_gate,
    )
    port = _watched_port(launcher, RejectingCustody(), actor_host, lambda _pid: "birth:test")
    completions = []
    port._handoff = lambda completion, _receipt: completions.append(completion) or True
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        _wait_for(lambda: port.in_flight == 0, timeout=5.0)
        (completion,) = completions
        assert completion.error is failure
        assert completion.process is None
        assert process.running is False
    finally:
        assert port.close(time.monotonic() + 5.0)


def test_pid_appears_during_launch_reaches_completion_and_registry(
    tmp_path, actor_host
) -> None:
    process = _WatchedProcess()
    created = threading.Event()
    release = threading.Event()
    completions: list[object] = []
    port, registry = _real_registry_port(
        tmp_path,
        _ObservedLauncher(process, created, release),
        actor_host,
        lambda _pid: "birth:late",
        completions,
    )
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        assert created.wait(2.0)
        process.pid = 44001
        release.set()
        _assert_final_identity(port, registry, completions, 44001, "birth:late")
    finally:
        release.set()
        assert port.close(time.monotonic() + 2.0)


def test_pid_appearing_before_launch_end_is_used_for_completion_and_registry(
    tmp_path, actor_host
) -> None:
    process = _WatchedProcess()
    created = threading.Event()
    release = threading.Event()
    completions: list[object] = []
    port, registry = _real_registry_port(
        tmp_path,
        _ObservedLauncher(process, created, release),
        actor_host,
        lambda _pid: "birth:near-end",
        completions,
    )
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        assert created.wait(2.0)
        process.pid = 44002
        release.set()
        _assert_final_identity(port, registry, completions, 44002, "birth:near-end")
    finally:
        release.set()
        assert port.close(time.monotonic() + 2.0)


def test_child_replacement_during_launch_reaches_completion_and_registry(
    tmp_path, actor_host
) -> None:
    process = _WatchedProcess(44003)
    created = threading.Event()
    release = threading.Event()
    completions: list[object] = []
    port, registry = _real_registry_port(
        tmp_path,
        _ObservedLauncher(process, created, release),
        actor_host,
        lambda pid: f"birth:{pid}",
        completions,
    )
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        assert created.wait(2.0)
        process.pid = 44004
        release.set()
        _assert_final_identity(port, registry, completions, 44004, "birth:44004")
    finally:
        release.set()
        assert port.close(time.monotonic() + 2.0)


def test_unreadable_marker_is_retried_before_completion_and_registry_update(
    tmp_path, actor_host
) -> None:
    process = _WatchedProcess(44005)
    created = threading.Event()
    release = threading.Event()
    first_read = threading.Event()
    allow_marker = threading.Event()
    reads = 0
    completions: list[object] = []

    def identity_reader(_pid: int) -> str | None:
        nonlocal reads
        reads += 1
        if reads == 1:
            first_read.set()
            return None
        assert allow_marker.wait(2.0)
        return "birth:retry"

    port, registry = _real_registry_port(
        tmp_path,
        _ObservedLauncher(process, created, release),
        actor_host,
        identity_reader,
        completions,
    )
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        assert created.wait(2.0)
        assert first_read.wait(2.0)
        allow_marker.set()
        release.set()
        _assert_final_identity(port, registry, completions, 44005, "birth:retry")
        assert reads >= 3
    finally:
        allow_marker.set()
        release.set()
        assert port.close(time.monotonic() + 2.0)


def test_pid_watcher_reads_identity_and_submits_refresh_only_on_change(actor_host) -> None:
    process = _WatchedProcess()
    created = threading.Event()
    release = threading.Event()
    custody = _CountingCustody()
    identity_reads: list[int] = []
    launcher = _ObservedLauncher(process, created, release)
    port = _watched_port(
        launcher,
        custody,
        actor_host,
        lambda pid: identity_reads.append(pid) or "birth:watched",
    )
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        assert created.wait(2.0)
        process.pid = 43121
        assert custody.refreshed.wait(2.0)
        release.set()
        _wait_for(lambda: port.in_flight == 0, timeout=2.0)
        counts = (len(identity_reads), custody.refreshes)
        time.sleep(0.15)
        assert counts == (2, 1)
        assert (len(identity_reads), custody.refreshes) == counts
    finally:
        release.set()
        assert port.close(time.monotonic() + 2.0)


def test_pid_watcher_ends_when_launch_returns_without_startup_settled(actor_host) -> None:
    process = _WatchedProcess()
    created = threading.Event()
    release = threading.Event()
    release.set()
    custody = _CountingCustody()
    identity_reads: list[int] = []
    port = _watched_port(
        _ObservedLauncher(process, created, release),
        custody,
        actor_host,
        lambda pid: identity_reads.append(pid) or "birth:watched",
    )
    try:
        port.start("correlation", "harness", 0, 0, _spec())
        assert created.wait(2.0)
        _wait_for(lambda: port.in_flight == 0, timeout=2.0)
        counts = (len(identity_reads), custody.refreshes)
        time.sleep(0.15)
        assert counts == (0, 0)
        assert (len(identity_reads), custody.refreshes) == counts
    finally:
        assert port.close(time.monotonic() + 2.0)


def test_real_launcher_interactive_host_failure_is_translated(actor_host, fake_programs) -> None:
    events: list[object] = []

    def unavailable(*_args) -> object:
        raise OSError("terminal host is unavailable")

    launcher = HarnessLauncher(
        interactive_connectors={"claude": unavailable},
        python_delivery_gate=python_worker_delivery_gate,
        
    )
    port = ProcessIoPort(
        launcher,
        emit=lambda event: (events.append(event) or (PortAdmission.ACCEPTED, 0)),
        delivery_failed=lambda event, error: None,
        generation_reader=lambda: 0,
        orphan_processes=_CountingCustody(),
        process_owner_factory=own_process,
        actor_host=actor_host,
    )
    port._handoff = lambda completion, receipt: events.append(completion) or True
    try:
        port.start("correlation", "harness", 0, 0, HarnessLaunchSpec("claude", "agent"))
        _wait_for(lambda: port.in_flight == 0, timeout=2.0)
        assert len(events) == 1
        assert getattr(events[0].error, "code", None) == "TERMINAL_HOST_UNAVAILABLE"
    finally:
        assert port.close(time.monotonic() + 2.0)


def test_managed_runtime_stop_drains_a_launch_that_settles_within_limit(
    tmp_path, actor_host
) -> None:
    launcher = _InFlightLauncher()
    runtime = ManagedHarnessRuntime(
        launcher,
        actor_host=actor_host,
        restart_backoff_seconds=0,
        failure_budget=0,
        orphan_state_path=tmp_path / "orphans.json",
    )
    closed = False
    try:
        assert runtime.start(_spec())
        launcher.processes[0].running = False
        runtime.reconcile()
        assert launcher.entered.wait(5.0)

        stop_requested = threading.Event()
        stop_finished = threading.Event()
        original_request = runtime._facade._request

        def request(command, expected, *, timeout=None):
            if isinstance(command, StopHarnessesCommand):
                stop_requested.set()
            return original_request(command, expected, timeout=timeout)

        runtime._facade._request = request

        def stop() -> None:
            runtime.stop(0.5)
            stop_finished.set()

        stopper = threading.Thread(target=stop)
        stopper.start()
        assert stop_requested.wait(5.0)
        launcher.release.set()
        assert stop_finished.wait(5.0)
        stopper.join(5.0)
        assert runtime.drain_complete
        assert launcher.finished.wait(5.0)
        assert all(not process.running for process in launcher.processes)
        closed = True
    finally:
        launcher.release.set()
        if not closed:
            runtime.stop(5.0)


@pytest.mark.parametrize("harness", ["jev", "claude"])
def test_managed_runtime_stop_reports_incomplete_launch_until_later_stop(
    tmp_path, actor_host, harness
) -> None:
    launcher = _InFlightLauncher()
    runtime = ManagedHarnessRuntime(
        launcher,
        actor_host=actor_host,
        restart_backoff_seconds=0,
        failure_budget=0,
        orphan_state_path=tmp_path / "orphans.json",
    )
    closed = False
    try:
        assert runtime.start(_spec(harness=harness))
        launcher.processes[0].running = False
        runtime.reconcile()
        assert launcher.entered.wait(5.0)

        stop_requested = threading.Event()
        stop_finished = threading.Event()
        original_request = runtime._facade._request

        def request(command, expected, *, timeout=None):
            if isinstance(command, StopHarnessesCommand):
                stop_requested.set()
            return original_request(command, expected, timeout=timeout)

        runtime._facade._request = request
        started = time.monotonic()

        def stop() -> None:
            runtime.stop(0.1)
            stop_finished.set()

        stopper = threading.Thread(target=stop)
        stopper.start()
        assert stop_requested.wait(5.0)
        assert stop_finished.wait(5.0)
        stopper.join(5.0)
        elapsed = time.monotonic() - started
        assert elapsed >= 0.08
        assert elapsed < 1.0
        assert not runtime.drain_complete

        launcher.release.set()
        assert launcher.finished.wait(5.0)
        runtime.stop(5.0)
        assert runtime.drain_complete
        assert all(not process.running for process in launcher.processes)
        closed = True
    finally:
        launcher.release.set()
        if not closed:
            runtime.stop(5.0)
