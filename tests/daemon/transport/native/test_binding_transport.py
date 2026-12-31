from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
from itertools import count
from pathlib import Path

import pytest

from mobe._core import actors

_SOCKET_SEQUENCE = count()
_SOCKET_SEQUENCE_LOCK = threading.Lock()


@pytest.fixture
def unix_socket_endpoint():
    """Reserve a short private socket path independent of pytest's TMPDIR."""
    if os.name != "posix":
        pytest.skip("Zenoh unixsock transport requires Unix")
    with _SOCKET_SEQUENCE_LOCK:
        serial = next(_SOCKET_SEQUENCE)
    with tempfile.TemporaryDirectory(prefix=f"mobe-p-{os.getpid()}-{serial}-", dir="/tmp") as directory:
        yield f"unixsock-stream/{Path(directory) / 's.sock'}"


def _endpoint() -> str:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return f"tcp/127.0.0.1:{port}"


def _transport(*, listen: list[str] | None = None, connect: list[str] | None = None, mode: str = "peer"):
    return actors.transport.Transport(
        listen=list(listen or []),
        connect=list(connect or []),
        mode=mode,
        lease_ms=30_000,
        keep_alive=4,
        connect_retry_initial_ms=500,
        connect_retry_max_ms=8_000,
        connect_retry_multiplier=2.0,
        multicast_enabled=False,
        gossip_enabled=False,
        shared_memory=False,
    )


def _fd_targets() -> set[str]:
    targets = set()
    for entry in os.listdir("/proc/self/fd"):
        try:
            targets.add(os.readlink(f"/proc/self/fd/{entry}"))
        except OSError:
            pass
    return targets


def _driver_fd_count() -> int:
    return sum(
        1
        for target in _fd_targets()
        if "eventpoll" in target or "eventfd" in target
    )


def _run_callback_roundtrip() -> None:
    listener = None
    last_error = None
    endpoint = ""
    for _ in range(5):
        endpoint = _endpoint()
        try:
            listener = _transport(listen=[endpoint])
        except Exception as error:
            last_error = error
        else:
            break
    if listener is None:
        if last_error is not None:
            raise last_error
        raise AssertionError("native transport listener did not open")

    received: list[bytes] = []
    registration = None
    client = None
    try:
        registration = listener.subscribe(
            "mobe/v1/inbox/actor/message",
            lambda _key, payload, _kind, _generation: received.append(bytes(payload)),
            17,
        )
        client = _transport(connect=[endpoint])
        deadline = time.monotonic() + 10.0
        while not received and time.monotonic() < deadline:
            client.put("mobe/v1/inbox/actor/message", b"cycle")
            time.sleep(0.05)
        assert b"cycle" in received
    finally:
        if registration is not None:
            registration.close()
        if client is not None:
            client.close()
        listener.close()


def test_repeated_transport_cycles_keep_warmed_fd_count():
    if sys.platform != "linux":
        pytest.skip("Linux proc fd targets are required")
    baseline = _driver_fd_count()
    for _ in range(3):
        _run_callback_roundtrip()
    assert _driver_fd_count() == baseline


def test_engine_does_not_open_linux_io_driver():
    if sys.platform != "linux":
        pytest.skip("Linux proc fd targets are required")
    before = _fd_targets()

    class ExpectedError(Exception):
        code = "E_TEST"
        detail = "expected"

    engine = actors.Engine(
        policies={"p": (3, 60, 0.05, 0.2, 0.1)},
        jitter_seed=1,
        event_sink=lambda _event: None,
        expected_error_type=ExpectedError,
    )
    try:
        driver_fds = _fd_targets() - before
        assert not any(
            "eventpoll" in target or "eventfd" in target for target in driver_fds
        ), driver_fds
    finally:
        assert engine.shutdown(2.0)


def test_transport_module_contract_and_callback_roundtrip():
    assert actors.transport.TRANSPORT_ABI_VERSION == 1
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    received: list[tuple[str, bytes, str, int]] = []
    registration = listener.subscribe(
        "mobe/v1/inbox/actor/message",
        lambda key, payload, kind, generation: received.append(
            (key, bytes(payload), kind, generation)
        ),
        17,
    )
    client = _transport(connect=[endpoint])
    try:
        client.put("mobe/v1/inbox/actor/message", b"payload")
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        assert received == [("mobe/v1/inbox/actor/message", b"payload", "put", 17)]
        assert listener.listen == (endpoint,)
        assert client.connect == (endpoint,)
    finally:
        registration.close()
        client.close()
        listener.close()


def test_unixsock_callback_roundtrip(unix_socket_endpoint):
    listener = _transport(listen=[unix_socket_endpoint])
    received: list[bytes] = []
    registration = listener.subscribe(
        "mobe/v1/inbox/actor/message",
        lambda _key, payload, _kind, _generation: received.append(bytes(payload)),
        19,
    )
    client = _transport(connect=[unix_socket_endpoint])
    try:
        client.put("mobe/v1/inbox/actor/message", b"unix")
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        assert received == [b"unix"]
    finally:
        registration.close()
        client.close()
        listener.close()


def test_callback_failure_emits_event_and_lane_continues():
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    events: list[str] = []
    received: list[bytes] = []
    failed = threading.Event()
    callback_failed = False

    def event_sink(name, _fields):
        events.append(name)
        if name == "zenoh.subscriber.callback_failed":
            failed.set()

    def callback(_key, payload, _kind, _generation):
        nonlocal callback_failed
        if not callback_failed:
            callback_failed = True
            raise RuntimeError("callback failed")
        received.append(bytes(payload))

    listener.set_event_sink(event_sink)
    registration = listener.subscribe(
        "mobe/v1/inbox/actor/message", callback, 23
    )
    client = _transport(connect=[endpoint])
    try:
        client.put("mobe/v1/inbox/actor/message", b"first")
        client.put("mobe/v1/inbox/actor/message", b"second")
        assert failed.wait(5)
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        assert received == [b"second"]
        assert "zenoh.subscriber.callback_failed" in events
    finally:
        registration.close()
        client.close()
        listener.close()


def test_lane_overload_emits_event_and_counter():
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    overflow = threading.Event()
    started = threading.Event()
    release = threading.Event()

    def callback(_key, _payload, _kind, _generation):
        started.set()
        release.wait(10)

    def observe(name, _fields):
        if name == "zenoh.subscriber.overflow":
            overflow.set()

    listener.set_event_sink(observe)
    registration = listener.subscribe(
        "mobe/v1/inbox/actor/message", callback, 29
    )
    client = _transport(connect=[endpoint])
    try:
        client.put("mobe/v1/inbox/actor/message", b"start")
        assert started.wait(5)
        for _ in range(12_000):
            client.put("mobe/v1/inbox/actor/message", b"payload")
        assert overflow.wait(5)
        assert listener.callback_overflow_count() > 0
    finally:
        release.set()
        registration.close()
        client.close()
        listener.close()


def test_query_pool_overload_emits_event_and_counter():
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    overflow = threading.Event()
    started = threading.Event()
    release = threading.Event()
    started_count = 0
    started_lock = threading.Lock()

    def handler(_selector):
        nonlocal started_count
        with started_lock:
            started_count += 1
            if started_count >= 4:
                started.set()
        release.wait(5)
        return b"reply"

    def observe(name, _fields):
        if name == "zenoh.queryable.overflow":
            overflow.set()

    listener.set_event_sink(observe)
    registration = listener.declare_queryable(
        "mobe/v1/org/request/node", handler, 31
    )
    clients = [_transport(connect=[endpoint]) for _ in range(280)]
    threads: list[threading.Thread] = []
    try:
        def request(transport):
            transport.get("mobe/v1/org/request/node", None, 2.0, False)

        threads = [
            threading.Thread(target=request, args=(transport,))
            for transport in clients
        ]
        for thread in threads:
            thread.start()
        assert started.wait(5)
        assert overflow.wait(5)
        assert listener.query_overflow_count() > 0
        assert listener.callback_overflow_count() == 0
    finally:
        release.set()
        for thread in threads:
            thread.join(5)
        registration.close()
        for transport in clients:
            transport.close()
        listener.close()


def test_self_query_and_handler_failure_contract():
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    nested = listener.declare_queryable(
        "mobe/v1/msg/status/**", lambda _selector: b"nested", 37
    )
    self_query = listener.declare_queryable(
        "mobe/v1/org/request/node",
        lambda _selector: str(
            len(listener.get("mobe/v1/msg/status/node", None, 1.0, False)[0])
        ).encode(),
        37,
    )
    client = _transport(connect=[endpoint])
    try:
        samples, errors = client.get(
            "mobe/v1/org/request/node", None, 2.0, False
        )
        assert errors == []
        assert samples[0][1] == b"1"
    finally:
        self_query.close()
        nested.close()
        client.close()
        listener.close()


def test_handler_failure_and_disjoint_reply_key_map_to_contract_error():
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    registration = listener.declare_query_handler(
        "mobe/v1/org/fs/blob/*",
        lambda _selector, _payload: [
            ("mobe/v1/org/fs/blob/one", b"one"),
            ("mobe/v1/org/request/node", b"wrong"),
        ],
        41,
    )
    client = _transport(connect=[endpoint])
    try:
        samples, errors = client.get(
            "mobe/v1/org/fs/blob/*", b"request", 2.0, True
        )
        assert samples == [("mobe/v1/org/fs/blob/one", b"one", "put", 1)]
        assert errors == ["QUERY_HANDLER_FAILED"]
    finally:
        registration.close()
        client.close()
        listener.close()


def test_generation_survives_reconfigure():
    endpoint = _endpoint()
    listener = _transport(listen=[endpoint])
    received: list[int] = []
    registration = listener.subscribe(
        "mobe/v1/inbox/actor/message",
        lambda _key, _payload, _kind, generation: received.append(generation),
        43,
    )
    client = _transport(connect=[endpoint])
    try:
        listener.reconfigure_connect([])
        client.reconfigure_connect([endpoint])
        client.put("mobe/v1/inbox/actor/message", b"reconfigured")
        deadline = time.monotonic() + 5
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        assert received == [43]
    finally:
        registration.close()
        client.close()
        listener.close()


def test_transport_closed_error_message():
    transport = _transport()
    transport.close()
    try:
        transport.put("mobe/v1/inbox/actor/message", b"payload")
    except actors.transport.TransportClosed as error:
        assert "session closed" in str(error)
    else:
        raise AssertionError("closed transport accepted a put")


@pytest.mark.parametrize("timeout", [float("inf"), 1e300, 1e19, float("nan"), -1.0])
def test_extreme_timeouts_are_bounded_instead_of_panicking(timeout) -> None:
    transport = _transport(listen=[_endpoint()])
    try:
        for read in (
            lambda: transport.get_liveliness("mobe/v1/liveliness/actor/*", timeout),
            lambda: transport.get("mobe/v1/org/request/none", None, timeout, False),
        ):
            try:
                read()
            except actors.transport.TransportTimeout:
                assert not timeout > 0
    finally:
        transport.close(timeout if timeout > 0 else 15.0)
    assert transport.session_health()["state"] == "closed"
