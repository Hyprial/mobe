"""``ZenohTransport.close`` ends the thread that logs zenoh's events."""

from __future__ import annotations

import socket
import threading
import time

import pytest

from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig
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
        transport._stop_diagnostic_logger(0.05)
        assert time.monotonic() - started < 2.0
        assert "zenoh.diagnostic.still_running" in caplog.text
    finally:
        release.set()
