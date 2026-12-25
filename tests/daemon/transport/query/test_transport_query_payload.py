# Decision record (OrgFS package S, 2026-11-25): the journal key builders
# (``orgfs_log*``, ``orgfs_sync``, ``orgfs_snapshot``) are deleted with the
# journal mesh.  Generic query tests use the protocol 3 sync key; the journal
# key layout is spelled literally where a test still proves it is unused.
# Decision record (S6 slice A1, 2026-12-22): behavioural query/callback tests
# run on both python and rust through ``open_transport_session`` (wrapping
# ``build_native_transport`` in ``TransportSessionAuthority``), using contract
# ``KeySpace`` families where the original test used ad-hoc keys.
# Ruling 8: legacy payloadless ``get`` on ``orgfs3-sync`` is tested in the
# mixed-fleet direction (Python observer -> Rust owner) plus Python/Python.
# Ruling 9: query worker thread bounds assert 4 ``mobe-zenoh-query-*`` Python
# workers on Python and zero new Python threads across registrations on Rust.
# Ruling 10: a raising query handler is logged to the Python logger on both.
# Python-only tests in this file (raw eclipse-zenoh ``Query`` handle lifetime):
# - test_query_can_reply_from_another_thread_after_direct_callback_returns: exercises private _session.declare_queryable and zenoh.handlers.Callback/Query.reply/Query.drop.
# - test_query_dropped_after_direct_callback_returns_completes_without_reply: exercises private _session.declare_queryable and zenoh.handlers.Callback/Query.drop.
from __future__ import annotations

from collections.abc import Iterator
import queue
import threading
import time

import pytest
import zenoh

from mobe.core.edge.adapters.transport.transport import KeySpace, ZenohConfig, ZenohTransport
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.core.runtime.ports.transport import TransportSession
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    require_transport_impl,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def isolated_transport_environment(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(params=IMPLEMENTATIONS)
def impl(request: pytest.FixtureRequest) -> str:
    return require_transport_impl(request.param)


@pytest.fixture
def pair(impl: str) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority]]:
    endpoint = free_endpoint()
    owner = open_transport_session(impl, listen=(endpoint,))
    try:
        observer = open_transport_session(impl, connect=(endpoint,))
    except BaseException:
        owner.close()
        raise
    try:
        wait_pair_connected(owner, observer)
        yield owner, observer
    finally:
        observer.close()
        owner.close()


def _python_pair() -> tuple[ZenohTransport, ZenohTransport]:
    endpoint = free_endpoint()
    owner = ZenohTransport(ZenohConfig(listen=(endpoint,)))
    observer = ZenohTransport(ZenohConfig(connect=(endpoint,)))
    time.sleep(0.3)
    return owner, observer


def _assert_query_completed(replies, *, within: float = 1.0) -> None:
    started = time.monotonic()
    with pytest.raises(Exception, match="empty and closed"):
        replies.recv()
    assert time.monotonic() - started < within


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



@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_query_handler_can_put_with_a_timeout_on_the_same_session(impl: str) -> None:
    transport = open_transport_session(impl)
    received = queue.Queue()
    put_key = KeySpace().inbox("handler", "put")
    query_key = KeySpace().orgfs3_sync("space", "handler")

    def handler(key, payload):
        transport.put(put_key, payload, timeout=1)
        yield key, b"reply"

    try:
        assert isinstance(transport, TransportSession)
        transport.subscribe(put_key, received.put)
        transport.declare_query_handler(query_key, handler)
        replies = transport.query(query_key, b"body", all_replies=True)
        assert [reply.payload for reply in replies] == [b"reply"]
        assert received.get(timeout=2).payload == b"body"
    finally:
        transport.close()


@pytest.mark.parametrize(
    ("owner_impl", "observer_impl"),
    [("python", "python"), ("rust", "python")],
    ids=["python-python", "rust-owner-python-observer"],
)
def test_new_handler_accepts_legacy_get_without_a_payload(
    owner_impl: str, observer_impl: str
) -> None:
    endpoint = free_endpoint()
    owner = open_transport_session(owner_impl, listen=(endpoint,))
    try:
        observer = open_transport_session(observer_impl, connect=(endpoint,))
    except BaseException:
        owner.close()
        raise
    key = KeySpace().orgfs3_sync("space", "node")
    seen: list[bytes | None] = []

    def handler(_selector: str, payload: bytes | None):
        seen.append(payload)
        return [(key, b"legacy")]

    wait_pair_connected(owner, observer)
    registration = owner.declare_query_handler(key, handler)
    try:
        time.sleep(0.3)
        replies = observer.get(key, timeout=2.0)
        assert [sample.payload for sample in replies] == [b"legacy"]
        assert seen == [None]
    finally:
        registration.close()
        observer.close()
        owner.close()


def test_callback_registrations_do_not_create_one_python_thread_each(impl: str) -> None:
    """Subscriber/queryable count must not determine the process thread count.

    Zenoh's default indirect Python callback owns one ``pyo3-closure`` thread
    per declaration.  A daemon has declarations for every live actor and route,
    so that default turns ordinary route churn into hundreds of parked threads.
    The transport's bounded dispatch lanes are the thread owners instead.
    """

    endpoint = free_endpoint()
    owner = open_transport_session(impl, listen=(endpoint,))
    try:
        observer = open_transport_session(impl, connect=(endpoint,))
    except BaseException:
        owner.close()
        raise
    wait_pair_connected(owner, observer)
    keys = KeySpace()
    all_threads_baseline = {thread.ident for thread in threading.enumerate()}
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
        if impl == "python":
            query_workers = {
                thread.ident
                for thread in threading.enumerate()
                if thread.name.startswith("mobe-zenoh-query-")
                and thread.ident not in query_worker_baseline
            }
            assert len(query_workers) == 4
        else:
            new_python_threads = [
                thread.name
                for thread in threading.enumerate()
                if thread.ident not in all_threads_baseline
            ]
            assert new_python_threads == []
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

    if impl == "python":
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
    handler_release = threading.Event()
    handler_finished = threading.Event()
    sample_received = threading.Event()

    def slow_handler(_selector: str) -> bytes:
        handler_entered.set()
        try:
            handler_release.wait(30.0)
            return b"done"
        finally:
            handler_finished.set()

    queryable = owner.declare_queryable(query_key, slow_handler)
    subscriber = owner.subscribe(sample_sub_key, lambda _sample: sample_received.set())
    results: list[bytes] = []

    def run_query() -> None:
        results.extend(
            sample.payload for sample in observer.get(query_key, timeout=40.0)
        )

    query_thread = threading.Thread(target=run_query, name="slow-query-client")
    try:
        try:
            time.sleep(0.3)
            query_thread.start()
            assert handler_entered.wait(10.0)
            observer.put(sample_pub_key, b"during-query")
            assert sample_received.wait(20.0), "subscriber stalled behind slow query handler"
            assert not handler_finished.is_set(), "query handler finished before subscriber delivery"
        finally:
            handler_release.set()
            if query_thread.ident is not None:
                query_thread.join(10.0)
        assert not query_thread.is_alive()
        assert results == [b"done"]
    finally:
        queryable.close()
        subscriber.close()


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
