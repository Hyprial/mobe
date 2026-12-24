"""The wait of ``tests.support.frozen_waits``: frozen time is free, a slow or lost event is not.

A freeze is produced without a platform call: with a long switch interval, a
thread that computes keeps the interpreter and no other thread runs.
"""

from __future__ import annotations

from collections.abc import Iterator
import sys
import threading
import time

import pytest

from tests.support import frozen_waits
from tests.support.frozen_waits import FreezeMeter, wait_unfrozen


@pytest.fixture
def freeze() -> Iterator[object]:
    interval = sys.getswitchinterval()

    def hold(seconds: float) -> None:
        sys.setswitchinterval(30.0)
        try:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                pass
        finally:
            sys.setswitchinterval(interval)

    yield hold
    sys.setswitchinterval(interval)


def _never() -> bool:
    return False


def test_a_freeze_longer_than_the_limit_leaves_time_for_the_work(freeze) -> None:
    polls: list[int] = []

    def predicate() -> bool:
        polls.append(1)
        if len(polls) == 2:
            freeze(1.0)
        return len(polls) == 5

    wait_unfrozen(predicate, timeout=0.5, description="the event")


def test_a_predicate_that_waits_for_a_lock_gets_no_extra_time() -> None:
    lock, held = threading.Lock(), threading.Event()

    def hold() -> None:
        with lock:
            held.set()
            time.sleep(1.0)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(10)

    def predicate() -> bool:
        with lock:
            return True

    try:
        with pytest.raises(AssertionError, match="frozen 0.000s; it came true, but too late"):
            wait_unfrozen(predicate, timeout=0.5, description="the event")
    finally:
        holder.join()


def test_an_event_that_never_comes_fails_at_the_limit() -> None:
    began = time.monotonic()
    with pytest.raises(AssertionError, match="timed out waiting for the event"):
        wait_unfrozen(_never, timeout=0.3, description="the event")
    assert time.monotonic() - began >= 0.3


def test_the_meter_counts_long_pauses_and_not_short_ones() -> None:
    now = [100.0]
    meter = FreezeMeter(clock=lambda: now[0])
    for step in (0.02, 0.24, 2.2, 0.02):
        now[0] += step
        meter.beat()
    assert meter.frozen() == pytest.approx(2.2)


def test_the_meter_counts_a_pause_it_has_not_recorded_yet() -> None:
    now = [100.0]
    meter = FreezeMeter(clock=lambda: now[0])
    now[0] += 2.2
    assert meter.frozen() == pytest.approx(2.2)
    meter.beat()
    assert meter.frozen() == pytest.approx(2.2)


def test_the_credit_is_bounded() -> None:
    now = [100.0]
    meter = FreezeMeter(clock=lambda: now[0])
    for _ in range(1000):
        now[0] += 1.0
        meter.beat()
    assert meter.frozen() == frozen_waits.FROZEN_CREDIT


def test_a_timeout_reports_the_state_and_the_stack_of_the_stuck_thread() -> None:
    entered, release = threading.Event(), threading.Event()

    def stuck_here() -> None:
        entered.set()
        release.wait(30)

    worker = threading.Thread(target=stuck_here, name="stuck-worker")
    worker.start()
    try:
        assert entered.wait(10)
        with pytest.raises(AssertionError) as failure:
            wait_unfrozen(_never, timeout=0.05, description="the event", state=lambda: "queue holds 3")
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
            wait_unfrozen(_never, timeout=0.05, description="the event", state=lambda: release.wait(30))
    finally:
        release.set()


def test_no_measuring_thread_is_left_behind() -> None:
    wait_unfrozen(lambda: True, timeout=1.0, description="the event")
    assert "frozen-wait-meter" not in {thread.name for thread in threading.enumerate()}
