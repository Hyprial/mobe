"""A failing timer, send or close never leaves the announce window stuck (#1808, O1)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.composition.binding import AnnounceWindow
from mobe.core.edge.adapters.transport.transport import KeySpace, TransportSample
from mobe.core.engine.scheduler import GenerationScheduler

from .support import ManualTimers, Node, seed, wait_until


def _failing_once(cls: type) -> Callable[..., threading.Timer]:
    left = [1]

    def build(delay: float, function: Callable[..., None], args: tuple = ()) -> threading.Timer:
        timer = cls(delay, function, args=args)
        if left:
            left.pop()

            def start() -> None:
                raise RuntimeError("can't start new thread")

            timer.start = start
        return timer

    return build


def test_a_timer_that_cannot_start_does_not_stop_later_announces() -> None:
    timers = GenerationScheduler(timer_factory=_failing_once(threading.Timer))
    sent: list[int] = []
    window = AnnounceWindow(lambda: not sent.append(1), timers)
    try:
        window.note_change()
        assert len(sent) == 1
        window.note_change()
        assert len(sent) == 2
    finally:
        window.close_window()
        assert timers.shutdown()


def test_a_failed_send_without_a_timer_goes_out_with_the_next_request() -> None:
    timers = GenerationScheduler(timer_factory=_failing_once(threading.Timer))
    results = [False]
    sent: list[int] = []

    def send() -> bool:
        sent.append(1)
        return results.pop() if results else True

    window = AnnounceWindow(send, timers)
    try:
        window.note_change()
        window.note_change()
        assert len(sent) == 2
    finally:
        window.close_window()
        assert timers.shutdown()


def test_startup_survives_a_timer_that_cannot_start(tmp_path: Path) -> None:
    spaces = seed(tmp_path.resolve(), 1)
    node = Node(tmp_path.resolve())
    schedule = node.timers.schedule

    def refuse(*_args: object) -> bool:
        raise RuntimeError("can't start new thread")

    node.timers.schedule = refuse
    try:
        node.bind()
        assert node.native.announces == [spaces]
        node.timers.schedule = schedule
        node.runtime.purge_space(spaces[0])
        assert node.native.announces[-1] == []
    finally:
        node.close()


@pytest.mark.parametrize("results", [[False, True, True], [True, False, True], [False, False, True, True]])
def test_a_peer_gets_two_successful_sends(results: list[bool]) -> None:
    timers = ManualTimers()
    left = list(results)
    window = AnnounceWindow(lambda: left.pop(0), timers)
    window.note_change(repeat=True)
    for _ in range(6):
        timers.fire()
    assert left == []
    assert timers.armed == {}


def test_a_closed_window_leaves_no_timer(tmp_path: Path) -> None:
    timers = ManualTimers()
    window = AnnounceWindow(lambda: True, timers)
    window.note_change()
    assert timers.armed
    window.close_window()
    assert timers.armed == {}


def test_a_timer_armed_while_the_window_closes_sends_nothing() -> None:
    timers = ManualTimers()
    schedule = timers.schedule
    sent: list[int] = []
    window = AnnounceWindow(lambda: not sent.append(1), timers)

    def close_then_schedule(*args: object) -> bool:
        assert window.close_window()
        return schedule(*args)

    timers.schedule = close_then_schedule
    window.note_change(repeat=True)
    timers.fire()
    assert len(sent) == 1
    assert timers.armed == {}


def test_a_peer_seen_by_the_directory_worker_gets_two_announces(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 1)
    node = Node(tmp_path)
    try:
        node.bind()
        node.timers.fire()
        node.native.announces.clear()
        node.runtime._admit_directory_sample(  # noqa: SLF001 - what the transport calls
            "liveliness", TransportSample(KeySpace().actor_liveliness("node-b"), b"")
        )
        wait_until(lambda: bool(node.timers.armed))
        node.timers.fire()
        node.timers.fire()
        assert node.native.announces == [spaces, spaces]
    finally:
        node.close()
