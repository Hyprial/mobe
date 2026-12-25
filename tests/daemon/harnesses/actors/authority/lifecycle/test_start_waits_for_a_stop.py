"""A start waits for the stop of the same member that this daemon handed over before it.

The stop and the start run on different threads, and the closing program may have neither
a process number nor a marker.  Only the hand-over of the stop says that it is closing.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.processes.orphan import previous
from mobe.core.app.processes.orphan.models import PreviousProgram
from mobe.core.app.processes.orphan.previous import FORCE_SECONDS, STOP_SECONDS, end_previous_programs
from mobe.core.runtime.harness.actor import io_port
from mobe.core.runtime.ports import PreviousProgramRemains

from ..support import _wait_for
from .test_io_port_watch import _CountingCustody, _spec, _watched_port, _WatchedProcess


class _Custody(_CountingCustody):
    def __init__(self) -> None:
        super().__init__()
        self.waited: list[float] = []

    def end_previous(self, *_args, waited: float = 0.0, **_kwargs) -> tuple[str, ...]:
        self.waited.append(waited)
        return ()

    def observe_stop(self, *_args, **_kwargs) -> str:
        return "closing"

    def collect_once(self) -> int:
        return 0


class _SlowToClose(_WatchedProcess):
    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self.order, self.begun, self.release = order, threading.Event(), threading.Event()

    def stop(self) -> None:
        self.begun.set()
        assert self.release.wait(5.0)
        self.order.append("closed")
        self.running = False


@pytest.fixture
def rig(actor_host):  # type: ignore[no-untyped-def]
    order: list[str] = []

    def launch(_spec) -> _WatchedProcess:  # type: ignore[no-untyped-def]
        order.append("launched")
        return _WatchedProcess()

    custody, old, results = _Custody(), _SlowToClose(order), []
    port = _watched_port(SimpleNamespace(start=launch), custody, actor_host, lambda _pid: "marker")
    port._handoff = lambda completion, receipt: results.append(completion) or True

    def start(harness_id: str = "claude:worker"):  # type: ignore[no-untyped-def]
        port.start("start", harness_id, 2, 1, _spec(harness_id.partition(":")[2]))

    def started():  # type: ignore[no-untyped-def]
        _wait_for(lambda: any(result.correlation_id == "start" for result in results), timeout=3.0)
        return next(result for result in results if result.correlation_id == "start")

    yield SimpleNamespace(port=port, custody=custody, old=old, order=order, start=start, started=started,
                          stop=lambda: port.stop("stop", "claude:worker", 1, 1, old, None))
    old.release.set()
    port.close(time.monotonic() + 3.0)


@pytest.mark.parametrize("harness_id", ["claude:worker", "codex:worker"])
def test_the_start_comes_once_and_after_the_close(rig, harness_id) -> None:
    """Also with another program for the same member."""
    rig.stop()
    rig.start(harness_id)
    assert rig.old.begun.wait(2.0)
    time.sleep(0.3)
    assert rig.order == []
    rig.old.release.set()
    assert rig.started().error is None and rig.order == ["closed", "launched"]
    assert 0.2 < rig.custody.waited[0] < 3.0


def test_a_close_that_takes_too_long_refuses_with_the_reason(rig, monkeypatch) -> None:
    monkeypatch.setattr(io_port, "PREVIOUS_SECONDS", 0.2, raising=False)
    rig.stop()
    rig.start()
    error = rig.started().error
    assert isinstance(error, PreviousProgramRemains) and error.reason == "closing"
    assert "was still being closed after 10 seconds" in str(error) and "Start it again" in str(error)
    assert rig.order == []


def test_a_daemon_that_stops_ends_the_wait_at_once(rig) -> None:
    rig.stop()
    rig.start()
    assert rig.old.begun.wait(2.0)
    begun = time.monotonic()
    rig.port.close(begun)
    assert "mobe is stopping" in str(rig.started().error) and time.monotonic() - begun < 1.0
    assert rig.order == []


def test_another_member_does_not_wait(rig) -> None:
    rig.stop()
    rig.start("claude:other")
    assert rig.started().error is None and rig.order == ["launched"] and rig.custody.waited == [0.0]


def test_a_stop_that_was_not_taken_holds_nothing_back(rig) -> None:
    rig.port._slots = threading.BoundedSemaphore(1)
    assert rig.port._slots.acquire(blocking=False)
    rig.stop()
    rig.port._slots.release()
    rig.start()
    assert rig.started().error is None and rig.order == ["launched"] and not rig.old.begun.is_set()


@pytest.mark.parametrize(("waited", "sent"), [(9.6, ["term"]), (2.0, ["term"]), (1.9, ["term", "kill"])])
def test_only_a_program_that_had_its_full_time_is_forced(monkeypatch, waited, sent) -> None:
    """The wait is part of the ten seconds; the clock is the test's own."""
    signals: list[str] = []
    now = [0.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(previous, "time", clock)

    def look(signal, _answer):  # type: ignore[no-untyped-def]
        signals.extend([signal] if signal else [])
        return (PreviousProgram("claude:worker", 7, "running"),)

    with pytest.raises(PreviousProgramRemains) as refused:
        end_previous_programs(look, lambda: False, None, waited=waited)
    assert refused.value.reason == "running" and signals == sent
    assert now[0] == pytest.approx(io_port.PREVIOUS_SECONDS - waited, abs=0.2)
    assert io_port.PREVIOUS_SECONDS == STOP_SECONDS + FORCE_SECONDS
