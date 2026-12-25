"""``ZenohTransport.close`` waits for the threads it told to stop."""

from __future__ import annotations

import socket
import threading
import time

import pytest

from mobe.core.app.application.netendpoints.endpoints import _open_transport
from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig
from mobe.core.edge.adapters.transport.transport.zenoh.dispatchers import join_stopped
from mobe.core.edge.adapters.transport.transport.zenoh.transport import ZenohTransport


def _endpoint() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return f"tcp/127.0.0.1:{probe.getsockname()[1]}"


def _python_threads() -> set[threading.Thread]:
    """Threads that Python started; native threads calling in are not ours to end."""

    dummy = threading._DummyThread  # type: ignore[attr-defined]
    return {thread for thread in threading.enumerate() if not isinstance(thread, dummy)}


@pytest.fixture
def transport():  # type: ignore[no-untyped-def]
    transport = ZenohTransport(ZenohConfig(listen=(_endpoint(),), connect=()))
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


def test_a_blocked_callback_costs_close_a_second_and_a_warning(
    transport: ZenohTransport, caplog: pytest.LogCaptureFixture
) -> None:
    entered, release = threading.Event(), threading.Event()

    def blocked(_sample: object) -> None:
        entered.set()
        release.wait(10.0)

    transport.subscribe("probe/blocked", blocked)
    transport.put("probe/blocked", b"x")
    assert entered.wait(5.0)
    try:
        started = time.monotonic()
        transport.close()
        assert time.monotonic() - started < 3.0
        assert "zenoh.thread.still_running name=mobe-zenoh-callback-0" in caplog.text
    finally:
        release.set()


def test_the_production_opener_leaves_no_python_thread_after_close() -> None:
    """Uses the public surface only, so it holds for every transport implementation."""

    before = _python_threads()
    listen = _endpoint()
    first, _, _ = _open_transport(ZenohConfig(listen=(listen,), connect=()), ())
    second, _, _ = _open_transport(ZenohConfig(listen=(), connect=(listen,)), ())
    received = threading.Event()
    key = "mobe/v1/inbox/probe/threads"
    try:
        first.subscribe(key, lambda _sample: received.set())
        deadline = time.monotonic() + 10.0
        while not received.wait(0.05) and time.monotonic() < deadline:
            second.put(key, b"x")
        assert received.is_set()
        opened = {thread.name for thread in _python_threads() - before}
        assert not [name for name in opened if "pyo3-closure" in name]
    finally:
        second.close()
        first.close()
    assert {thread.name for thread in _python_threads() - before} == set()
