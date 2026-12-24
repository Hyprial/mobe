"""A worker that lost its child does not start another while the daemon stops (#2580)."""

from __future__ import annotations

import threading
import time

from mobe.core.runtime.harness.streaming import SequentialTurnProcess
from tests.support.actor_hosts import new_actor_host

_WAIT = 10.0


class _Client:
    def __init__(self, broken: bool, entered: threading.Event) -> None:
        self._broken = broken
        self._entered = entered

    async def __aenter__(self) -> _Client:
        self._entered.set()
        if self._broken:
            raise ConnectionError("the child is gone")
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def interrupt(self) -> None:
        return None


class _Worker:
    def __init__(self, *, broken: bool, delay: float) -> None:
        self.connects = 0
        self.broken = broken
        self.entered = threading.Event()
        self.process = SequentialTurnProcess(
            harness="pi",
            label="halted pi RPC",
            client_factory=self._connect,
            thread_name="halted-reconnect",
            reconnect_delay_seconds=delay,
            reconnect_delay_max_seconds=max(delay, 30.0),
            actor_host=new_actor_host(),
        )
        assert self.entered.wait(_WAIT)

    def _connect(self) -> _Client:
        self.connects += 1
        return _Client(self.broken, self.entered)


def _failed_once(process: SequentialTurnProcess) -> None:
    deadline = time.monotonic() + _WAIT
    while process.last_error is None:
        assert time.monotonic() < deadline, "the connection never failed"
        time.sleep(0.01)


def test_a_reconnecting_worker_ends_its_wait_and_connects_no_more() -> None:
    worker = _Worker(broken=True, delay=30.0)
    _failed_once(worker.process)
    try:
        worker.process.halt_reconnect()
        worker.process._thread.join(_WAIT)

        assert not worker.process._thread.is_alive()
        assert worker.connects == 1
        assert not worker.process.wait_ready(timeout=0.0)
    finally:
        worker.process.stop()


def test_a_fast_reconnect_loop_ends_too() -> None:
    worker = _Worker(broken=True, delay=0.01)
    try:
        worker.process.halt_reconnect()
        worker.process._thread.join(_WAIT)
        seen = worker.connects
        time.sleep(0.3)

        assert not worker.process._thread.is_alive()
        assert worker.connects == seen
    finally:
        worker.process.stop()


def test_a_connected_worker_goes_on_until_it_is_stopped() -> None:
    worker = _Worker(broken=False, delay=0.01)
    try:
        assert worker.process.wait_ready(timeout=_WAIT)
        worker.process.halt_reconnect()
        time.sleep(0.3)

        assert worker.process.running
        assert worker.connects == 1
    finally:
        worker.process.stop()
    assert not worker.process.running
