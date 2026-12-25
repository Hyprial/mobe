"""What became of a dispatch whose completion was lost, held back or came late.

The limits only keep a test from hanging: ``LIMIT_SECONDS`` for the test,
``HELD_SECONDS`` for a worker the test holds back. ``running`` lets go of such a worker and
stops the runtime, also when the test failed (#2932).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import threading
import time
import pytest
from mobe.core.engine import AdmissionResult
from mobe.kernel import HarnessLaunchSpec
from mobe.core.runtime.ports import HarnessDelivery, HarnessResult
from mobe.core.runtime.harness.runtime.ports import HarnessReadyObserved, WaitHarnessReadyCommand
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime

from ..support import (
    WAIT_TIMEOUT_SECONDS,
    _Process,
    _envelope,
    _spec,
    _wait_for,
)

LIMIT_SECONDS = max(20.0, WAIT_TIMEOUT_SECONDS)
HELD_SECONDS = 3 * LIMIT_SECONDS


@pytest.fixture
def running() -> Iterator[Callable[..., ManagedHarnessRuntime]]:
    started: list[tuple[ManagedHarnessRuntime, tuple[threading.Event, ...]]] = []

    def start(launcher: object, *held: threading.Event) -> ManagedHarnessRuntime:
        supervisor = ManagedHarnessRuntime(launcher)
        started.append((supervisor, held))
        supervisor.start(_spec())
        return supervisor

    yield start
    for supervisor, held in started:
        for event in held:
            event.set()
        supervisor.stop(LIMIT_SECONDS)


def test_dispatch_completion_lost_with_generation_is_replayed_without_reenqueue(running) -> None:
    enqueue_entered = threading.Event()
    release_enqueue = threading.Event()

    class _Streaming(_Process):
        def __init__(self) -> None:
            super().__init__()
            self.enqueues = 0

        def enqueue(self, _delivery: HarnessDelivery) -> bool:
            self.enqueues += 1
            enqueue_entered.set()
            assert release_enqueue.wait(HELD_SECONDS)
            return True

        def drain_results(self) -> tuple[HarnessResult, ...]:
            return ()

        def interrupt(self, delivery_id: str, *, timeout: float = 1.0) -> bool:
            del delivery_id, timeout
            return True

    class _StreamingLauncher:
        def __init__(self) -> None:
            self.process = _Streaming()

        def start(self, _spec: HarnessLaunchSpec) -> _Streaming:
            return self.process

    launcher = _StreamingLauncher()
    supervisor = running(launcher, release_enqueue)
    actor = supervisor._actor
    io = actor._io
    assert io is not None
    first_completion_admitted = threading.Event()
    real_emit = io._emit

    def observe_emit(completion: object) -> tuple[AdmissionResult, int]:
        result = real_emit(completion)
        admission = result[0]
        if admission is AdmissionResult.ACCEPTED:
            first_completion_admitted.set()
        return result

    io._emit = observe_emit
    crash_once = True

    def fail_once(_event: object) -> None:
        nonlocal crash_once
        if crash_once:
            crash_once = False
            raise RuntimeError("crash before queued completion")

    actor.subscribe_events(fail_once)
    delivery = HarnessDelivery("d1", "c1", "a", "worker", "hello")
    outcomes: list[bool] = []
    projection = actor.projection
    projection._lock.acquire()
    try:
        caller = threading.Thread(
            target=lambda: outcomes.append(supervisor.dispatch(_envelope(delivery))),
            daemon=True,
        )
        caller.start()
        assert enqueue_entered.wait(LIMIT_SECONDS)
        old_generation = actor.generation
        assert actor._admit(object()) is AdmissionResult.ACCEPTED
        release_enqueue.set()
        assert first_completion_admitted.wait(LIMIT_SECONDS)
    finally:
        projection._lock.release()

    _wait_for(lambda: actor.generation > old_generation, LIMIT_SECONDS)
    caller.join(LIMIT_SECONDS)
    assert outcomes == [True]
    assert launcher.process.enqueues == 1
    _wait_for(lambda: io.in_flight == 0, LIMIT_SECONDS)
    assert len(actor._calls) == 0


def test_held_completion_beyond_old_deadline_keeps_single_claim_and_custody(running) -> None:
    class _Streaming(_Process):
        def __init__(self) -> None:
            super().__init__()
            self.enqueues = 0

        def enqueue(self, _delivery: HarnessDelivery) -> bool:
            self.enqueues += 1
            return True

        def drain_results(self) -> tuple[HarnessResult, ...]:
            return ()

        def interrupt(self, delivery_id: str, *, timeout: float = 1.0) -> bool:
            del delivery_id, timeout
            return True

    class _StreamingLauncher:
        def __init__(self) -> None:
            self.process = _Streaming()

        def start(self, _spec: HarnessLaunchSpec) -> _Streaming:
            return self.process

    launcher = _StreamingLauncher()
    supervisor = running(launcher)
    actor = supervisor._actor
    io = actor._io
    assert io is not None
    real_emit = io._emit
    completion_admitted = threading.Event()
    admissions = 0

    def observe_emit(completion: object) -> tuple[AdmissionResult, int]:
        nonlocal admissions
        result = real_emit(completion)
        if result[0] is AdmissionResult.ACCEPTED:
            admissions += 1
            completion_admitted.set()
        return result

    io._emit = observe_emit
    outcomes: list[bool] = []
    caller = threading.Thread(
        target=lambda: outcomes.append(
            supervisor.dispatch(
                _envelope(HarnessDelivery("held", "c", "a", "worker", "hello"))
            )
        ),
        daemon=True,
    )
    actor.projection._lock.acquire()
    try:
        caller.start()
        assert completion_admitted.wait(LIMIT_SECONDS)
        time.sleep(2.1)
        assert admissions == 1
        assert launcher.process.enqueues == 1
        assert caller.is_alive()
        assert io.in_flight == 1
    finally:
        actor.projection._lock.release()

    caller.join(LIMIT_SECONDS)
    assert outcomes == [True]
    assert admissions == 1
    assert launcher.process.enqueues == 1
    _wait_for(lambda: io.in_flight == 0, LIMIT_SECONDS)


def test_reply_timeout_cancels_registry_and_late_completion_is_ignored(running) -> None:
    entered = threading.Event()
    release = threading.Event()

    class _ReadyProcess(_Process):
        def wait_ready(self, *, timeout: float | None = None) -> bool:
            del timeout
            entered.set()
            return release.wait(HELD_SECONDS)

    class _ReadyLauncher:
        def start(self, _spec: HarnessLaunchSpec) -> _ReadyProcess:
            return _ReadyProcess()

    supervisor = running(_ReadyLauncher(), release)
    def invoke() -> None:
        with pytest.raises(TimeoutError, match="reply deadline"):
            supervisor._facade._request(
                WaitHarnessReadyCommand(
                    "timeout-correlation", "codex", "worker", 2.0
                ),
                HarnessReadyObserved,
                timeout=0.01,
            )

    waiter = threading.Thread(target=invoke, daemon=True)
    waiter.start()
    assert entered.wait(LIMIT_SECONDS)
    _wait_for(lambda: len(supervisor._actor._calls) == 1, LIMIT_SECONDS)
    waiter.join(LIMIT_SECONDS)
    assert len(supervisor._facade._pending) == 0

    release.set()
    _wait_for(lambda: len(supervisor._actor._calls) == 0, LIMIT_SECONDS)
    assert len(supervisor._actor._calls) == 0
