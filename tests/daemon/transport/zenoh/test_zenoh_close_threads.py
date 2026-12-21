"""``ZenohTransport.close`` waits for the threads it told to stop."""

from __future__ import annotations

import socket
import threading
import time

import pytest

from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig
from mobe.core.edge.adapters.transport.transport.zenoh.dispatchers import join_stopped
from mobe.core.edge.adapters.transport.transport.zenoh.transport import ZenohTransport


@pytest.fixture
def transport():  # type: ignore[no-untyped-def]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        endpoint = f"tcp/127.0.0.1:{probe.getsockname()[1]}"
    transport = ZenohTransport(ZenohConfig(listen=(endpoint,), connect=()))
    yield transport
    transport.close()


def _hold_logger(transport: ZenohTransport, wait) -> None:  # type: ignore[no-untyped-def]
    """Keep the event thread inside one event, as a slow log or sink does."""

    entered, emit = threading.Event(), transport._emit_diagnostic

    def slow(event: str, *args: object, **fields: object) -> None:
        if event == "zenoh.probe.event":
            entered.set()
            wait()
        emit(event, *args, **fields)

    transport._emit_diagnostic = slow  # type: ignore[method-assign]
    transport._offer_diagnostic(("probe", {"kind": "put", "zid": "z"}))
    assert entered.wait(5.0)


def test_close_returns_after_the_event_thread_ended(transport: ZenohTransport) -> None:
    _hold_logger(transport, lambda: time.sleep(0.3))
    transport.close()
    assert not transport._diagnostic_thread.is_alive()


def test_a_stuck_event_thread_does_not_hold_close(
    transport: ZenohTransport, caplog: pytest.LogCaptureFixture
) -> None:
    release = threading.Event()
    _hold_logger(transport, release.wait)
    try:
        started = time.monotonic()
        join_stopped((transport._diagnostic_thread,), started + 0.05)
        assert time.monotonic() - started < 2.0
        assert "zenoh.thread.still_running name=mobe-zenoh-events" in caplog.text
    finally:
        release.set()


def test_close_returns_after_the_callback_threads_ended(transport: ZenohTransport) -> None:
    entered = threading.Event()

    def slow(_sample: object) -> None:
        entered.set()
        time.sleep(0.3)

    transport.subscribe("probe/close", slow)
    transport.put("probe/close", b"x")
    assert entered.wait(5.0)
    [worker] = [thread for thread in transport._dispatcher._threads if thread is not None]
    transport.close()
    assert not worker.is_alive()


def test_a_callback_may_close_its_own_transport(transport: ZenohTransport) -> None:
    closed = threading.Event()

    def close(_sample: object) -> None:
        transport.close()
        closed.set()

    transport.subscribe("probe/self-close", close)
    transport.put("probe/self-close", b"x")
    assert closed.wait(5.0)
