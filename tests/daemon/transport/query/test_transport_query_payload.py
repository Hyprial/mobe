# Decision record (OrgFS package S, 2026-11-25): the journal key builders
# (``orgfs_log*``, ``orgfs_sync``, ``orgfs_snapshot``) are deleted with the
# journal mesh.  Generic query tests use the protocol 3 sync key; the journal
# key layout is spelled literally where a test still proves it is unused.
# Decision record (S6 slice A1, 2026-12-22): behavioural query/callback tests
# run on both python and rust through ``build_native_transport`` wrapped in
# ``TransportSessionAuthority`` (as in ``tests/daemon/transport/parity``), using
# contract ``KeySpace`` families where the original test used ad-hoc keys.
# The two raw ``zenoh.Query`` lifetime tests stay Python-only because Rust does
# not expose raw ``zenoh.Query`` handles to Python.
from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from functools import cache
import queue
import socket
import threading
import time

import pytest
import zenoh

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport import KeySpace, ZenohConfig, ZenohTransport
from mobe.core.edge.adapters.transport.transport.native.loader import (
    RustBindingUnavailable,
    load_rust_transport,
)
from mobe.core.edge.adapters.transport.transport.native.selection import build_native_transport
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.core.runtime.ports import TransportKeyRejected
from tests.support.runtime.native_transport import warm_native_transport_runtime

_AUTHORITY_OPTIONS = {
    "actor_host_fallback": standalone_actor_host_registry,
    "scheduler_factory": create_generation_scheduler,
}


def _port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def isolated_transport_environment(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@cache
def _default_config():
    with closing(build_native_transport(None, implementation="python")) as native:
        return native.config


def _open_session(
    impl: str,
    *,
    listen: tuple[str, ...] = (),
    connect: tuple[str, ...] = (),
) -> TransportSessionAuthority:
    native = build_native_transport(
        replace(_default_config(), listen=listen, connect=connect),
        implementation=impl,
    )
    try:
        session = TransportSessionAuthority(native, **_AUTHORITY_OPTIONS)
    except BaseException:
        native.close()
        raise
    expected = "RustTransport" if impl == "rust" else "PythonTransport"
    reported = session.transport_info()["impl"]
    if type(native).__name__ != expected or reported != impl:
        session.close()
        pytest.fail(
            f"a {impl} session was requested; built {type(native).__name__}, "
            f"transport_info reports {reported}"
        )
    return session


def _wait_connected(owner: TransportSessionAuthority, observer: TransportSessionAuthority) -> None:
    keys = KeySpace()
    probe_key = keys.actor_liveliness(f"probe.{time.time_ns():x}")
    token = owner.declare_liveliness(probe_key)
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if any(sample.key == probe_key for sample in observer.get_liveliness(probe_key, timeout=0.2)):
                return
            time.sleep(0.02)
        pytest.fail("connected loopback pair did not exchange liveliness probe within 8s")
    finally:
        token.close()


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "impl" not in metafunc.fixturenames:
        return
    already_parametrized = any(
        mark.name == "parametrize"
        and (
            mark.args[0] == "impl"
            or (
                isinstance(mark.args[0], (list, tuple))
                and "impl" in mark.args[0]
            )
            or (
                isinstance(mark.args[0], str)
                and "impl" in [part.strip() for part in mark.args[0].split(",")]
            )
        )
        for mark in metafunc.definition.iter_markers()
    )
    if not already_parametrized:
        metafunc.parametrize("impl", ("python", "rust"), indirect=True)


@pytest.fixture
def impl(request: pytest.FixtureRequest) -> str:
    value = request.param
    if value == "rust":
        try:
            load_rust_transport()
        except RustBindingUnavailable as error:
            pytest.fail(
                f"the rust case needs the compiled transport binding: {error}",
                pytrace=False,
            )
    return value


@pytest.fixture
def pair(impl: str) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority]]:
    endpoint = f"tcp/127.0.0.1:{_port()}"
    owner = _open_session(impl, listen=(endpoint,))
    try:
        observer = _open_session(impl, connect=(endpoint,))
    except BaseException:
        owner.close()
        raise
    try:
        _wait_connected(owner, observer)
        yield owner, observer
    finally:
        observer.close()
        owner.close()


def _python_pair() -> tuple[ZenohTransport, ZenohTransport]:
    endpoint = f"tcp/127.0.0.1:{_port()}"
    owner = ZenohTransport(ZenohConfig(listen=(endpoint,)))
    observer = ZenohTransport(ZenohConfig(connect=(endpoint,)))
    time.sleep(0.3)
    return owner, observer


def _assert_query_completed(replies, *, within: float = 1.0) -> None:
    started = time.monotonic()
    with pytest.raises(Exception, match="empty and closed"):
        replies.recv()
    assert time.monotonic() - started < within


@pytest.mark.skipif(
    False,
    reason=(
        "Python-only: exercises raw eclipse-zenoh _session.declare_queryable and "
        "Query.reply/drop lifetime via private _session and zenoh.handlers.Callback; "
        "Rust does not expose raw zenoh.Query handles to Python"
    ),
)
def test_query_can_reply_from_another_thread_after_direct_callback_returns() -> None:
    """A Query owns its lifetime until drop, not until its callback returns."""

    owner, observer = _python_pair()
    key = "mobe/test/query-lifetime/reply"
    handed_off: queue.Queue[object] = queue.Queue()

    def hand_off(query: object) -> None:
        handed_off.put(query)

    registration = owner._session.declare_queryable(
        key,
        zenoh.handlers.Callback(hand_off, indirect=False),
        complete=True,
    )
    try:
        time.sleep(0.3)
        replies = observer._session.get(
            key,
            target=zenoh.QueryTarget.ALL,
            consolidation=zenoh.ConsolidationMode.NONE,
            timeout=2.0,
        )
        query = handed_off.get(timeout=1.0)

        def reply_later() -> None:
            # The direct callback has handed the Query to this test and
            # returned before this independent worker is even started.
            time.sleep(0.1)
            query.reply(key, b"late", encoding="application/octet-stream")
            query.drop()

        worker = threading.Thread(target=reply_later, name="late-query-reply")
        worker.start()
        reply = replies.recv()
        assert reply.ok.payload.to_bytes() == b"late"
        _assert_query_completed(replies)
        worker.join(1.0)
        assert not worker.is_alive()
    finally:
        registration.undeclare()
        observer.close()
        owner.close()


@pytest.mark.skipif(
    False,
    reason=(
        "Python-only: exercises raw eclipse-zenoh _session.declare_queryable and "
        "Query.drop lifetime via private _session and zenoh.handlers.Callback; "
        "Rust does not expose raw zenoh.Query handles to Python"
    ),
)
def test_query_dropped_after_direct_callback_returns_completes_without_reply() -> None:
    owner, observer = _python_pair()
    key = "mobe/test/query-lifetime/drop"
    handed_off: queue.Queue[object] = queue.Queue()
    registration = owner._session.declare_queryable(
        key,
        zenoh.handlers.Callback(handed_off.put, indirect=False),
        complete=True,
    )
    try:
        time.sleep(0.3)
        replies = observer._session.get(
            key,
            target=zenoh.QueryTarget.ALL,
            consolidation=zenoh.ConsolidationMode.NONE,
            timeout=2.0,
        )
        query = handed_off.get(timeout=1.0)
        worker = threading.Thread(target=query.drop, name="late-query-drop")
        worker.start()
        _assert_query_completed(replies)
        worker.join(1.0)
        assert not worker.is_alive()
    finally:
        registration.undeclare()
        observer.close()
        owner.close()


def test_orgfs_keys_are_canonical_and_reject_unsafe_segments() -> None:
    keys = KeySpace()

    assert keys.orgfs_blob("a" * 64) == f"mobe/v1/org/fs/blob/{'a' * 64}"
    assert keys.orgfs_announce("node") == "mobe/v1/org/fs/announce/node"

    with pytest.raises(ValueError):
        keys.orgfs_announce("node/with-slash")
    with pytest.raises(ValueError):
        keys.orgfs3_sync("space/with-slash", "node")


def test_query_delivers_payload_and_all_replies_disables_consolidation(pair) -> None:
    owner, observer = pair
    key = KeySpace().orgfs3_sync("space", "node")
    seen: list[tuple[str, bytes | None]] = []

    def handler(selector: str, payload: bytes | None):
        seen.append((selector, payload))
        return [(key, str(index).encode("ascii")) for index in range(5)]

    registration = owner.declare_query_handler(key, handler)
    try:
        time.sleep(0.3)
        consolidated = observer.query(key, b'{"request":true}', timeout=2.0)
        assert len(consolidated) == 1

        replies = observer.query(
            key, b'{"request":true}', timeout=2.0, all_replies=True
        )
        assert [int(sample.payload) for sample in replies] == [0, 1, 2, 3, 4]
        assert seen[-1] == (key, b'{"request":true}')
    finally:
        registration.close()


@pytest.mark.parametrize("size", [64 * 1024, 1024 * 1024])
def test_query_replies_support_frozen_payload_sizes(pair, size: int) -> None:
    owner, observer = pair
    key = KeySpace().orgfs3_sync("space", "node")
    response = b"x" * size
    registration = owner.declare_query_handler(
        key, lambda _selector, _payload: [(key, response)]
    )
    try:
        time.sleep(0.3)
        replies = observer.query(key, b"request", timeout=3.0, all_replies=True)
        assert [sample.payload for sample in replies] == [response]
    finally:
        registration.close()


@pytest.mark.parametrize(
    "impl",
    [
        "python",
        pytest.param(
            "rust",
            marks=pytest.mark.xfail(
                strict=True,
                raises=TransportKeyRejected,
                reason=(
                    "Rust gap: get on orgfs3-sync raises TransportKeyRejected because "
                    "contract/transport-wire/families.json omits get from query-handler families"
                ),
            ),
        ),
    ],
    indirect=True,
)
def test_new_handler_accepts_legacy_get_without_a_payload(pair) -> None:
    owner, observer = pair
    key = KeySpace().orgfs3_sync("space", "node")
    seen: list[bytes | None] = []

    def handler(_selector: str, payload: bytes | None):
        seen.append(payload)
        return [(key, b"legacy")]

    registration = owner.declare_query_handler(key, handler)
    try:
        time.sleep(0.3)
        replies = observer.get(key, timeout=2.0)
        assert [sample.payload for sample in replies] == [b"legacy"]
        assert seen == [None]
    finally:
        registration.close()


@pytest.mark.parametrize(
    "impl",
    [
        "python",
        pytest.param(
            "rust",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason=(
                    "Rust gap: Rust QueryPool runs 4 native OS threads "
                    "(mobe-transport-query-*) rather than 4 Python threading.Thread "
                    "workers named mobe-zenoh-query-* (0 seen in threading.enumerate())"
                ),
            ),
        ),
    ],
    indirect=True,
)
def test_callback_registrations_do_not_create_one_python_thread_each(impl: str) -> None:
    """Subscriber/queryable count must not determine the process thread count.

    Zenoh's default indirect Python callback owns one ``pyo3-closure`` thread
    per declaration.  A daemon has declarations for every live actor and route,
    so that default turns ordinary route churn into hundreds of parked threads.
    The transport's bounded dispatch lanes are the thread owners instead.
    """

    endpoint = f"tcp/127.0.0.1:{_port()}"
    owner = _open_session(impl, listen=(endpoint,))
    try:
        observer = _open_session(impl, connect=(endpoint,))
    except BaseException:
        owner.close()
        raise
    _wait_connected(owner, observer)
    keys = KeySpace()
    baseline = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.endswith("(pyo3-closure)")
    }
    query_worker_baseline = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("mobe-zenoh-query-")
    }
    registrations = []
    received = [threading.Event() for _ in range(12)]
    try:
        for index, event in enumerate(received):
            actor = f"callback-thread-{index}"
            sub_key = keys.inbox_all(actor)
            query_key = keys.custody_receipt("callback-thread", f"m{index}")
            registrations.append(
                owner.subscribe(sub_key, lambda _sample, ready=event: ready.set())
            )
            registrations.append(
                owner.declare_queryable(
                    query_key, lambda _selector, value=index: str(value).encode()
                )
            )

        time.sleep(0.3)
        for index, event in enumerate(received):
            actor = f"callback-thread-{index}"
            pub_key = keys.inbox(actor, "m")
            query_key = keys.custody_receipt("callback-thread", f"m{index}")
            observer.put(pub_key, b"sample")
            assert event.wait(2.0)
            assert [sample.payload for sample in observer.get(query_key, timeout=2.0)] == [
                str(index).encode()
            ]

        new_callback_threads = [
            thread.name
            for thread in threading.enumerate()
            if thread.ident not in baseline
            and thread.name.endswith("(pyo3-closure)")
        ]
        assert new_callback_threads == []
        query_workers = {
            thread.ident
            for thread in threading.enumerate()
            if thread.name.startswith("mobe-zenoh-query-")
            and thread.ident not in query_worker_baseline
        }
        assert len(query_workers) == 4
    finally:
        for registration in reversed(registrations):
            registration.close()
        observer.close()
        owner.close()

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        live = {
            thread.ident
            for thread in threading.enumerate()
            if thread.name.endswith("(pyo3-closure)")
        }
        if live <= baseline:
            break
        time.sleep(0.01)
    assert live <= baseline

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        live_query_workers = {
            thread.ident
            for thread in threading.enumerate()
            if thread.name.startswith("mobe-zenoh-query-")
        }
        if live_query_workers <= query_worker_baseline:
            break
        time.sleep(0.01)
    assert live_query_workers <= query_worker_baseline


def test_slow_query_handler_does_not_stall_subscriber_on_same_session(pair) -> None:
    owner, observer = pair
    keys = KeySpace()
    query_key = keys.custody_receipt("query-stall", "m1")
    sample_actor = "query-stall-actor"
    sample_sub_key = keys.inbox_all(sample_actor)
    sample_pub_key = keys.inbox(sample_actor, "sample")
    handler_entered = threading.Event()
    sample_received = threading.Event()

    def slow_handler(_selector: str) -> bytes:
        handler_entered.set()
        time.sleep(2.0)
        return b"done"

    queryable = owner.declare_queryable(query_key, slow_handler)
    subscriber = owner.subscribe(sample_sub_key, lambda _sample: sample_received.set())
    results: list[bytes] = []

    def run_query() -> None:
        results.extend(
            sample.payload for sample in observer.get(query_key, timeout=3.0)
        )

    query_thread = threading.Thread(target=run_query, name="slow-query-client")
    try:
        time.sleep(0.3)
        query_thread.start()
        assert handler_entered.wait(1.0)
        started = time.monotonic()
        observer.put(sample_pub_key, b"during-query")
        assert sample_received.wait(0.5), "subscriber stalled behind slow query handler"
        assert time.monotonic() - started < 0.75
        query_thread.join(3.0)
        assert not query_thread.is_alive()
        assert results == [b"done"]
    finally:
        queryable.close()
        subscriber.close()


@pytest.mark.parametrize(
    "impl",
    [
        "python",
        pytest.param(
            "rust",
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason=(
                    "Rust gap: raising query handler records TransportEvent.QueryableCallbackFailed "
                    "and replies QUERY_HANDLER_FAILED but does not log 'orgfs query handler failed' "
                    "to Python logger mobe.transport.zenoh"
                ),
            ),
        ),
    ],
    indirect=True,
)
def test_handler_exception_is_logged_and_queryable_survives(pair, caplog) -> None:
    owner, observer = pair
    key = KeySpace().orgfs3_sync("space", "node")
    calls = 0

    def handler(_selector: str, _payload: bytes | None):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("handler boom")
        return [(key, b"recovered")]

    registration = owner.declare_query_handler(key, handler)
    try:
        time.sleep(0.3)
        with caplog.at_level("ERROR", logger="mobe.transport.zenoh"):
            assert observer.query(key, b"first", timeout=0.5) == []
        assert "orgfs query handler failed" in caplog.text

        replies = observer.query(key, b"second", timeout=2.0)
        assert [sample.payload for sample in replies] == [b"recovered"]
    finally:
        registration.close()
