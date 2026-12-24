"""The wait of ``tests.support.frozen_waits``: frozen time is free, a lost event is not."""

from __future__ import annotations

import threading

import pytest

from tests.support import frozen_waits
from tests.support.frozen_waits import wait_unfrozen


class Clock:
    """A clock whose sleeps take the time listed in ``steps`` before the normal interval."""

    def __init__(self, *steps: float) -> None:
        self.now = 100.0
        self.steps = list(steps)

    def __call__(self) -> float:
        return self.now

    def sleep(self, interval: float) -> None:
        self.now += self.steps.pop(0) if self.steps else interval


def _wait(clock: Clock, predicate, **options) -> None:
    wait_unfrozen(predicate, timeout=2.0, description="the event", clock=clock, sleep=clock.sleep, **options)


def test_a_freeze_longer_than_the_limit_leaves_the_full_limit_for_the_work() -> None:
    clock = Clock(2.2)
    _wait(clock, lambda: clock.now >= 100.0 + 2.2 + 1.9)


def test_a_freeze_inside_the_predicate_is_not_charged() -> None:
    clock = Clock()

    def predicate() -> bool:
        if clock.now == 100.0:
            clock.now += 2.2
        return clock.now >= 100.0 + 2.2 + 1.9

    _wait(clock, predicate)


def test_an_event_that_never_comes_fails_after_the_limit_and_no_later_than_the_freeze_added() -> None:
    clock = Clock(2.2)
    with pytest.raises(AssertionError, match="timed out waiting for the event"):
        _wait(clock, lambda: False)
    assert 4.1 < clock.now - 100.0 < 4.3


def test_short_delays_are_charged() -> None:
    clock = Clock(*[0.2] * 100)
    with pytest.raises(AssertionError, match="frozen 0.000s"):
        _wait(clock, lambda: False)
    assert clock.now - 100.0 < 2.3


def test_a_process_that_keeps_freezing_still_ends_the_wait() -> None:
    clock = Clock(*[1.0] * 1000)
    with pytest.raises(AssertionError):
        _wait(clock, lambda: False)
    assert clock.now - 100.0 < frozen_waits.FROZEN_CREDIT + 4.0


def test_a_timeout_reports_the_state_and_the_stack_of_the_stuck_thread() -> None:
    release = threading.Event()

    def stuck_here() -> None:
        release.wait(30)

    worker = threading.Thread(target=stuck_here, name="stuck-worker")
    worker.start()
    try:
        with pytest.raises(AssertionError) as failure:
            _wait(Clock(), lambda: False, state=lambda: "queue holds 3")
    finally:
        release.set()
        worker.join()
    report = str(failure.value)
    assert "state: queue holds 3" in report
    assert "-- thread stuck-worker" in report and "in stuck_here" in report


def test_a_state_that_cannot_be_read_does_not_hide_the_stacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(frozen_waits, "STATE_SECONDS", 0.05)
    release = threading.Event()
    try:
        with pytest.raises(AssertionError, match="(?s)state: not readable within.*-- thread MainThread"):
            _wait(Clock(), lambda: False, state=lambda: release.wait(30))
    finally:
        release.set()
