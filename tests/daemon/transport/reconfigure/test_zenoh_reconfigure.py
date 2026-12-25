"""ZenohTransport.reconfigure_connect: dial a new endpoint set without a restart.

zenoh-python 1.9 has no live setter for a session's connect endpoints, so the
transport rebuilds only its session and replays every live declaration onto
it (forwarding defaults plan §C, step 2; the brief interruption is approved).
These run against real loopback sessions: the claim is that TRAFFIC reaches a
peer the session did not dial before, through the declarations the caller
already holds -- not that a new tuple was stored.

``Mesh``: reconfigure beside running sends and queries (#2144). ``a`` dials ``b``,
so replacing a's session with the same endpoint connects it again at once.
``synced`` returns when both sides see every declaration the other made before.
Tests that hold on both transports are in
tests/daemon/transport/parity/contract/test_control_barrier_traffic.py.

``Pauses``: two owners pause the query handlers of one native session (#2144);
neither lifts the pause of the other. The authority pauses them with
``drain_queries`` until ``resume_queries``; a reopen of the native session pauses
them for itself. Both limits are 5 s in the product. Here ``expire`` ends the limit
of the first, and the second waits long enough for every step a test makes.

Decision record (S6 slice A1, 2026-12-22): behavioural reconfigure tests run on
both python and rust through ``open_transport_session`` (wrapping
``build_native_transport`` in ``TransportSessionAuthority``), using contract
``KeySpace`` families where the original test used ad-hoc ``reconf/*`` keys.

Python-only tests in this file (no Rust factory/replay-injection seam from Python):
- test_a_close_that_raises_after_closing_is_still_replaced: replaces private _session with _FakeSession and monkeypatches zenoh.open.
- test_both_opens_failing_never_keeps_the_closed_session: replaces private _session and monkeypatches zenoh.open to fail both opens.
- test_a_failed_replay_still_clears_rebuilding: monkeypatches private ZenohTransport._replay and asserts private _rebuilding.
- test_a_publish_on_a_closed_session_reopens_and_retries_once: injects private _session with put_error and monkeypatches zenoh.open.
- test_concurrent_publishes_reopen_the_dead_session_once: injects private _session=_AlwaysClosedSession and monkeypatches zenoh.open to count opens.
- test_a_declare_on_a_closed_session_reopens_and_retries_once: injects private _session with declare_error and monkeypatches zenoh.open.
- test_a_degraded_session_recovers_without_a_terminal_attempt: mutates private _session/_replay/_emit_diagnostic/_DEGRADED_RECOVERY_* and monkeypatches zenoh.open.
- test_recovery_and_redial_never_install_two_sessions: mutates private _session/_DEGRADED_RECOVERY_* and monkeypatches zenoh.open to synchronize recovery with redial.

Ports (#2924): a port that was picked and released can be taken before it is opened.
A side whose address nobody needs listens on ``ANY_PORT``. zenoh 1.9 for Python does
not tell which port it got, so a side that is dialled goes through ``_listening``.
A taken port raises ``ZError`` in Python and ``TransportNativeError`` in Rust.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import socket
import time
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Timer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport import session_recovery
from mobe.core.edge.adapters.transport.transport.keys import KeySpace
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.core.edge.adapters.transport.transport.session_recovery import reopen_native_once
from mobe.core.edge.adapters.transport.transport.zenoh import transport as transport_module
from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig
from mobe.core.edge.adapters.transport.transport.presence import LivelinessDirectory
from mobe.core.edge.adapters.transport.transport.zenoh.transport import ZenohTransport
from mobe.core.runtime.ports import TransportNativeError
from mobe.kernel import AdmissionResult, GenerationScheduler
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    open_transport_session,
    require_transport_impl,
)

WAIT = 20
ANY_PORT = "tcp/127.0.0.1:0"
PORT_ATTEMPTS = 5


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(params=IMPLEMENTATIONS)
def impl(request: pytest.FixtureRequest) -> str:
    return require_transport_impl(request.param)


def _endpoint() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return f"tcp/127.0.0.1:{probe.getsockname()[1]}"


def _listening[T](open_one: Callable[[ZenohConfig], T]) -> tuple[T, str]:
    """Open one that listens on a known port; take another port if this one is gone."""

    for _ in range(PORT_ATTEMPTS - 1):
        endpoint = _endpoint()
        try:
            return open_one(ZenohConfig(listen=(endpoint,))), endpoint
        except (transport_module.zenoh.ZError, TransportNativeError) as error:
            if "address already in use" not in str(error).lower():
                raise
    endpoint = _endpoint()
    return open_one(ZenohConfig(listen=(endpoint,))), endpoint


def _eventually(check: Callable[[], bool], *, act: Callable[[], None] | None = None, seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if act is not None:
            act()
        if check():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def pair(impl: str) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority, str]]:
    """A (dials nobody) and B (listening on b): not connected to each other."""

    b, b_listen = _listening(lambda config: open_transport_session(impl, listen=config.listen))
    try:
        a = open_transport_session(impl, listen=(ANY_PORT,))
        try:
            yield a, b, b_listen
        finally:
            a.close()
    finally:
        b.close()


@pytest.fixture
def python_pair() -> Iterator[tuple[ZenohTransport, ZenohTransport, str]]:
    b, b_listen = _listening(ZenohTransport)
    try:
        a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
        try:
            yield a, b, b_listen
        finally:
            a.close()
    finally:
        b.close()


def test_a_rebuilt_session_reaches_a_new_peer_through_existing_subscriptions(pair) -> None:
    a, b, b_endpoint = pair
    keys = KeySpace()
    actor = f"reconf-sub.{time.time_ns():x}"
    received: list[bytes] = []
    subscription = a.subscribe(keys.inbox_all(actor), lambda sample: received.append(sample.payload))

    b.put(keys.inbox(actor, "before"), b"before")
    time.sleep(0.5)
    assert received == []

    a.reconfigure_connect((b_endpoint,))

    assert _eventually(lambda: bool(received), act=lambda: b.put(keys.inbox(actor, "after"), b"after"))
    assert set(received) == {b"after"}
    subscription.close()


def test_orgfs_queryable_answers_after_responder_session_rebuild(pair) -> None:
    responder, requester, requester_endpoint = pair
    key = KeySpace().orgfs3_sync("space-large", "node-responder")
    seen: list[bytes | None] = []

    def answer(selector: str, payload: bytes | None):
        seen.append(payload)
        return [(selector, b"sync-page")]

    registration = responder.declare_query_handler(key, answer)
    responder.reconfigure_connect((requester_endpoint,))
    try:
        assert _eventually(
            lambda: bool(requester.query(key, b"sync-request", timeout=0.2))
        )
        replies = requester.query(key, b"sync-request-2", timeout=1.0)
        assert [reply.payload for reply in replies] == [b"sync-page"]
        assert seen[-1] == b"sync-request-2"
    finally:
        registration.close()


def test_a_registration_closed_before_the_rebuild_is_not_replayed(pair) -> None:
    a, b, b_endpoint = pair
    keys = KeySpace()
    actor = f"reconf-closed.{time.time_ns():x}"
    closed: list[bytes] = []
    live: list[bytes] = []
    a.subscribe(keys.inbox_all(actor), lambda sample: closed.append(sample.payload)).close()
    a.subscribe(keys.inbox_all(actor), lambda sample: live.append(sample.payload))

    assert a.projection().registrations == 1

    a.reconfigure_connect((b_endpoint,))

    assert _eventually(lambda: bool(live), act=lambda: b.put(keys.inbox(actor, "m"), b"m"))
    assert closed == []


def test_presence_is_rebuilt_not_carried_over(pair) -> None:
    """Departed peers must not stay "online" across a rebuild, and present ones
    must come back (the liveliness observers replay with history)."""

    a, b, b_endpoint = pair
    keys = KeySpace()
    token_key = f"{keys.prefix}/liveliness/actor/{keys.encode_identity('agent:o:n:peer')}"
    token = b.declare_liveliness(token_key)
    directory = LivelinessDirectory(a, keys, actor_host_fallback=standalone_actor_host_registry)
    try:
        a.reconfigure_connect((b_endpoint,))
        assert _eventually(lambda: directory.actor_online("agent:o:n:peer"))

        a.reconfigure_connect(())  # dial nobody: the peer is gone from A's view
        assert directory.actor_online("agent:o:n:peer") is False

        a.reconfigure_connect((b_endpoint,))
        assert _eventually(lambda: directory.actor_online("agent:o:n:peer"))
    finally:
        directory.close()
        token.close()


def test_an_invalid_endpoint_is_refused_before_the_session_is_touched(pair) -> None:
    a, b, b_endpoint = pair
    keys = KeySpace()
    actor = f"reconf-invalid.{time.time_ns():x}"
    a.reconfigure_connect((b_endpoint,))
    received: list[bytes] = []
    a.subscribe(keys.inbox_all(actor), lambda sample: received.append(sample.payload))

    with pytest.raises(ValueError):
        a.reconfigure_connect(("not-an-endpoint",))

    assert _eventually(lambda: bool(received), act=lambda: b.put(keys.inbox(actor, "still"), b"still"))


class _FakeSession:
    """A session whose close can raise after it has closed (zenoh 1.9)."""

    def __init__(self, *, close_error: Exception | None = None) -> None:
        self.closed = False
        self.close_error = close_error
        self.declared: list[str] = []
        self.puts: list[tuple[str, bytes]] = []
        self.put_error: Exception | None = None
        self.declare_error: Exception | None = None

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error

    def liveliness(self):
        return self

    def put(self, key, payload, **_kwargs):
        if self.put_error is not None:
            self.put_error, error = None, self.put_error
            raise error
        self.puts.append((key, payload))

    def declare_token(self, key):
        if self.declare_error is not None:
            self.declare_error, error = None, self.declare_error
            raise error
        self.declared.append(key)
        return _FakeToken()

    def zid(self) -> str:
        return "fake"


class _FakeToken:
    def close(self) -> None:
        return None


def test_a_close_that_raises_after_closing_is_still_replaced(monkeypatch) -> None:
    """zenoh 1.9 close can close the session and then raise; the rebuild must
    still open a new session instead of keeping the dead one."""

    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    fake_old = _FakeSession(close_error=RuntimeError("session closed"))
    opened = _FakeSession()
    a._session = fake_old
    monkeypatch.setattr(transport_module.zenoh, "open", lambda _config: opened)
    try:
        a.reconfigure_connect(())
        assert a._session is opened
        a.declare_liveliness("probe/after-close")
        assert opened.declared == ["probe/after-close"]
    finally:
        a.close()


def test_both_opens_failing_never_keeps_the_closed_session(monkeypatch) -> None:
    """If candidate and fallback opens both fail, the transport must not keep a
    closed session as its authority; it degrades and retries with a bound."""

    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    fake_old = _FakeSession(close_error=RuntimeError("session closed"))
    a._session = fake_old

    def fail(_config):
        raise RuntimeError("open failed")

    monkeypatch.setattr(transport_module.zenoh, "open", fail)
    try:
        with pytest.raises(RuntimeError, match="open failed"):
            a.reconfigure_connect(())
        assert a._session is not fake_old
        assert a._session is None
        with pytest.raises(RuntimeError, match="degraded|unavailable"):
            a.declare_liveliness("probe/degraded")
    finally:
        a.close()


def test_a_failed_replay_still_clears_rebuilding(python_pair, monkeypatch) -> None:
    """Replay runs inside the rebuild gate; an exception there must not leave
    every caller waiting forever."""

    a, b, b_endpoint = python_pair
    a.reconfigure_connect((b_endpoint,))

    def boom() -> None:
        raise RuntimeError("replay boom")

    monkeypatch.setattr(a, "_replay", boom)
    with pytest.raises(RuntimeError, match="replay boom"):
        a.reconfigure_connect(())
    monkeypatch.undo()
    assert a._rebuilding is None
    a.declare_liveliness("probe/after-boom")


def test_a_publish_on_a_closed_session_reopens_and_retries_once(monkeypatch) -> None:
    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    fake_old = _FakeSession()
    fake_old.put_error = RuntimeError("ZError: session closed")
    opened = _FakeSession()
    a._session = fake_old
    monkeypatch.setattr(transport_module.zenoh, "open", lambda _config: opened)
    try:
        a.put("probe/receipt", b"ack")
        assert opened.puts == [("probe/receipt", b"ack")]
    finally:
        a.close()


class _SubscriberSession(_FakeSession):
    def __init__(self) -> None:
        super().__init__()
        self.subscribers: dict[str, Callable[[object], None]] = {}

    def declare_subscriber(self, key, callback):
        self.subscribers[key] = callback
        return SimpleNamespace(undeclare=lambda: self.subscribers.pop(key, None))


@pytest.mark.parametrize("fail_start", [False, True], ids=["timer-starts", "timer-fails"])
def test_publish_reopens_and_replays_subscription_if_reopen_timer_cannot_start(
    monkeypatch, caplog, fail_start,
) -> None:
    old, opened = _SubscriberSession(), _SubscriberSession()
    sessions = iter((old, opened))
    monkeypatch.setattr(transport_module.zenoh, "open", lambda _config: next(sessions))
    monkeypatch.setattr(transport_module.zenoh.handlers, "Callback", lambda callback, **_: callback)
    started = []

    class ReopenTimer(Timer):
        def start(self):
            started.append(next(iter(self.args)))
            if fail_start and len(started) == 1:
                raise RuntimeError("can't start new thread")

    scheduler = GenerationScheduler(timer_factory=ReopenTimer)
    native = ZenohTransport()
    owner = TransportSessionAuthority(
        native, actor_host_fallback=standalone_actor_host_registry, scheduler=scheduler,
    )
    received = Future()
    try:
        owner.subscribe("live", received.set_result)
        assert set(old.subscribers) == {"live"}
        old.put_error = RuntimeError("session closed")
        owner.put("send", b"body")
        assert native._session is opened
        assert opened.puts == [("send", b"body")]
        assert set(opened.subscribers) == {"live"}
        opened.subscribers["live"](SimpleNamespace(
            key_expr="live", payload=SimpleNamespace(to_bytes=lambda: b"replayed"),
        ))
        sample = received.result(2)
        assert (sample.key, sample.payload) == ("live", b"replayed")
        assert started == ["callback-history-reopen"]
        assert list(scheduler._entries) == ([] if fail_start else started)
        warnings = [message for message in caplog.messages if "can't start new thread" in message]
        assert len(warnings) == int(fail_start)
        assert all("callback-history-reopen" in message for message in warnings)
    finally:
        owner.close()
        scheduler.shutdown()


class _AlwaysClosedSession(_FakeSession):
    def put(self, key, payload, **_kwargs):
        raise RuntimeError("ZError: session closed")


def test_concurrent_publishes_reopen_the_dead_session_once(monkeypatch) -> None:
    import threading

    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    dead = _AlwaysClosedSession()
    opened = _FakeSession()
    a._session = dead
    opens = 0

    def fake_open(_config):
        nonlocal opens
        opens += 1
        return opened

    monkeypatch.setattr(transport_module.zenoh, "open", fake_open)
    threads = 8
    barrier = threading.Barrier(threads)
    errors: list[BaseException] = []

    def publish(index: int) -> None:
        barrier.wait()
        try:
            a.put(f"probe/{index}", b"ack")
        except BaseException as error:  # noqa: BLE001 - surfaced below
            errors.append(error)

    workers = [threading.Thread(target=publish, args=(i,)) for i in range(threads)]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)
        assert not errors
        assert opens == 1
        assert len(opened.puts) == threads
    finally:
        a.close()


def test_a_declare_on_a_closed_session_reopens_and_retries_once(monkeypatch) -> None:
    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    fake_old = _FakeSession()
    fake_old.declare_error = RuntimeError("ZError: session closed")
    opened = _FakeSession()
    a._session = fake_old
    monkeypatch.setattr(transport_module.zenoh, "open", lambda _config: opened)
    try:
        registration = a.declare_liveliness("probe/live")
        assert opened.declared == ["probe/live"]
        registration.close()
    finally:
        a.close()


def test_a_degraded_session_recovers_without_a_terminal_attempt(monkeypatch) -> None:
    import time

    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    a._session = _AlwaysClosedSession()
    a._DEGRADED_RECOVERY_INITIAL_SECONDS = 0.01
    a._DEGRADED_RECOVERY_MAX_SECONDS = 0.02
    opened = _FakeSession()
    opens = 0
    events: list[str] = []
    original_emit = a._emit_diagnostic

    def record(event, message, *args, **fields):
        events.append(event)
        original_emit(event, message, *args, **fields)

    a._emit_diagnostic = record  # type: ignore[method-assign]

    def fake_open(_config):
        nonlocal opens
        opens += 1
        if opens <= 2:
            raise RuntimeError("open failed")
        return opened

    monkeypatch.setattr(transport_module.zenoh, "open", fake_open)

    def replay_boom() -> None:
        raise RuntimeError("replay boom")

    a._replay = replay_boom  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeError, match="open failed"):
            a.reconfigure_connect(())
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and a.session_health()["state"] != "open":
            time.sleep(0.01)
        assert a.session_health()["state"] == "open"
        assert a._session is opened
        assert a.session_health()["recoveryAttempts"] == 0
        assert "zenoh.session.replay_failed" in events
    finally:
        a.close()


def test_recovery_and_redial_never_install_two_sessions(monkeypatch) -> None:
    import threading
    import time

    a = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
    original = a._session
    original.close()
    a._session = _AlwaysClosedSession()
    a._DEGRADED_RECOVERY_INITIAL_SECONDS = 0.01
    a._DEGRADED_RECOVERY_MAX_SECONDS = 0.02
    recovery_open_started = threading.Event()
    release = threading.Event()
    sessions: list[_FakeSession] = []
    failures = {"n": 0}

    def fake_open(_config):
        if failures["n"] < 2:
            failures["n"] += 1
            raise RuntimeError("open failed")
        session = _FakeSession()
        sessions.append(session)
        if len(sessions) == 1:
            recovery_open_started.set()
            assert release.wait(2)
        return session

    monkeypatch.setattr(transport_module.zenoh, "open", fake_open)
    errors: list[BaseException] = []
    try:
        with pytest.raises(RuntimeError, match="open failed"):
            a.reconfigure_connect(())
        assert recovery_open_started.wait(2)

        def redial() -> None:
            try:
                a.reconfigure_connect(())
            except BaseException as error:  # noqa: BLE001 - surfaced below
                errors.append(error)

        worker = threading.Thread(target=redial)
        worker.start()
        time.sleep(0.05)  # the redial must wait on the reopen lock
        release.set()
        worker.join(3)
        assert not errors
        assert len(sessions) == 2
        recovery, redialed = sessions
        assert recovery.closed is True
        assert a._session is redialed
        assert a._rebuilding is None
    finally:
        release.set()
        a.close()


def test_a_unixsock_slot_locator_is_a_valid_reconfigure_target(pair, tmp_path) -> None:
    """The slot-pool locator shape (``unixsock-stream//abs/path``) must pass
    the pre-flight check: slot growth redials through here, and the pool's
    whole point is that the target may not be listening yet (hold mode)."""

    a, b, b_endpoint = pair
    slot = f"unixsock-stream/{tmp_path / 'slot-00'}"
    a.reconfigure_connect((b_endpoint, slot))
    assert a.config.connect == (b_endpoint, slot)

    # The malformed cousins are still refused.
    for bad in ("unixsock-stream/relative/path", "unixsock-stream/", "unixsock-stream"):
        with pytest.raises(ValueError):
            a.reconfigure_connect((bad,))


def _until(check: Callable[[], bool], seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def _authority(config: ZenohConfig) -> TransportSessionAuthority:
    return TransportSessionAuthority(
        ZenohTransport(config),
        actor_host_fallback=standalone_actor_host_registry,
        scheduler_factory=create_generation_scheduler,
    )


class Mesh:
    def __init__(self) -> None:
        self.b, self.endpoint = _listening(_authority)
        self.a = _authority(ZenohConfig(connect=(self.endpoint,)))
        self.native = self.a._native
        self.pool = ThreadPoolExecutor(8)
        self.call = self.pool.submit
        self.releases: list[Event] = []

    def event(self) -> Event:
        self.releases.append(Event())
        return self.releases[-1]

    def rebuild(self):
        return self.call(self.a.reconfigure_connect, (self.endpoint,))

    def refusing(self) -> bool:
        dispatcher = self.native._query_dispatcher
        return dispatcher._held or dispatcher._paused

    def synced(self) -> None:
        for owner, other in ((self.a, self.b), (self.b, self.a)):
            key = f"barrier/synced/{uuid4().hex}"
            owner.declare_queryable(key, lambda _selector: b"yes")
            assert _until(lambda other=other, key=key: bool(other.get(key, timeout=0.2)))

    def close(self) -> None:
        for release in self.releases:
            release.set()
        self.pool.shutdown(wait=True)
        self.a.close(WAIT)
        self.b.close(WAIT)


@pytest.fixture
def mesh() -> Iterator[Mesh]:
    rig = Mesh()
    try:
        yield rig
    finally:
        rig.close()


@pytest.mark.parametrize("failing", [1, 2], ids=["back-to-the-old-endpoints", "both-opens-failed"])
def test_a_query_is_cut_when_the_new_endpoints_do_not_open(mesh: Mesh, monkeypatch, failing: int) -> None:
    monkeypatch.setattr(session_recovery, "ACCEPTED_TRAFFIC_WAIT_SECONDS", 0.1, raising=False)
    entered, never = mesh.event(), mesh.event()

    def silent(selector: str, _payload: bytes | None):
        entered.set()
        never.wait(2 * WAIT)
        yield selector, b"late"

    mesh.b.declare_query_handler("barrier/slow", silent)
    mesh.b.declare_queryable("barrier/ready", lambda _selector: b"yes")
    mesh.synced()
    original = transport_module.zenoh.open
    refused: list[int] = []

    def open_session(config):
        if len(refused) < failing:
            refused.append(1)
            raise RuntimeError("synthetic open refused")
        return original(config)

    def answered() -> bool:
        try:
            return bool(mesh.a.get("barrier/ready", timeout=0.2))
        except Exception:  # noqa: BLE001 - no session yet
            return False

    asked = mesh.call(mesh.a.query, "barrier/slow", b"question", timeout=2.0 * WAIT)
    assert entered.wait(WAIT)
    monkeypatch.setattr(transport_module.zenoh, "open", open_session)
    with pytest.raises(RuntimeError, match="synthetic open refused"):
        mesh.rebuild().result(WAIT)
    with pytest.raises(TimeoutError, match="session was replaced"):
        asked.result(3 * WAIT)
    assert len(refused) == failing
    assert _until(answered, WAIT)


def test_a_session_that_reopens_between_drain_and_seal_stays_paused(mesh: Mesh, monkeypatch) -> None:
    mesh.a.declare_queryable("barrier/a", lambda _selector: b"yes")
    mesh.synced()
    paused: list[bool] = []
    drain = mesh.native.drain_queries

    def drain_then_reopen() -> None:
        drain()
        assert reopen_native_once(mesh.native, failed=mesh.native._session)
        paused.append(mesh.refusing())

    monkeypatch.setattr(mesh.native, "drain_queries", drain_then_reopen)
    mesh.rebuild().result(WAIT)
    assert paused == [True]
    assert not mesh.refusing()
    assert _until(lambda: bool(mesh.b.get("barrier/a", timeout=0.2)))


class Pauses:
    def __init__(self, monkeypatch) -> None:
        self.native = ZenohTransport(ZenohConfig(listen=(ANY_PORT,)))
        self.dispatcher = self.native._query_dispatcher
        self.pool = ThreadPoolExecutor(4)
        self.held, self.expire, self.reopening = Event(), Event(), Event()
        self.entered, self.release = Event(), Event()
        self.opening, self.open = Event(), Event()
        self.reopen_seconds = 2.0 * WAIT
        quiesce, open_session = self.dispatcher.quiesce, transport_module.zenoh.open

        def limited(_timeout: float, *, hold: bool = False) -> bool:
            if hold:
                drained = quiesce(0.0, hold=True)
                self.held.set()
                return drained or not self.expire.wait(WAIT)
            quiesce(0.0)
            self.reopening.set()
            return quiesce(self.reopen_seconds)

        def opened(config):
            self.opening.set()
            assert self.open.wait(WAIT)
            return open_session(config)

        monkeypatch.setattr(self.dispatcher, "quiesce", limited)
        monkeypatch.setattr(transport_module.zenoh, "open", opened)

    def submit(self, handler: Callable[[object], None] = lambda _payload: None) -> AdmissionResult:
        return self.dispatcher.submit("pause/key", handler, None, SimpleNamespace(drop=lambda: None))

    def run_handler(self) -> None:
        def handler(_payload: object) -> None:
            self.entered.set()
            assert self.release.wait(2 * WAIT)

        assert self.submit(handler) is AdmissionResult.ACCEPTED
        assert self.entered.wait(WAIT)

    def reopen(self):
        return self.pool.submit(reopen_native_once, self.native)

    def close(self) -> None:
        for event in (self.expire, self.release, self.open):
            event.set()
        self.pool.shutdown(wait=True)
        self.native.close()


@pytest.fixture
def pauses(monkeypatch) -> Iterator[Pauses]:
    rig = Pauses(monkeypatch)
    try:
        yield rig
    finally:
        rig.close()


@pytest.mark.parametrize("reopen", ["waiting", "replacing"])
def test_a_drain_that_times_out_does_not_lift_the_pause_of_a_reopen(pauses: Pauses, reopen: str) -> None:
    pauses.run_handler()
    drain = pauses.pool.submit(pauses.native.drain_queries)
    assert pauses.held.wait(WAIT)
    reopened = pauses.reopen()
    assert pauses.reopening.wait(WAIT)
    if reopen == "replacing":
        pauses.release.set()
        assert pauses.opening.wait(WAIT)
    pauses.expire.set()
    with pytest.raises(TimeoutError, match="did not drain"):
        drain.result(WAIT)
    assert pauses.submit() is AdmissionResult.OVERLOADED
    pauses.native.resume_queries()
    assert pauses.submit() is AdmissionResult.OVERLOADED
    assert not reopened.done()
    pauses.release.set()
    pauses.open.set()
    assert reopened.result(WAIT) is True
    assert pauses.submit() is AdmissionResult.ACCEPTED


@pytest.mark.parametrize("replaced", [True, False], ids=["replaced", "handlers-still-run"])
def test_a_reopen_that_ends_first_does_not_lift_the_pause_of_a_drain(pauses: Pauses, replaced: bool) -> None:
    pauses.open.set()
    if not replaced:
        pauses.reopen_seconds = 0.0
        pauses.run_handler()
    drain = pauses.pool.submit(pauses.native.drain_queries)
    assert pauses.held.wait(WAIT)
    assert pauses.reopen().result(WAIT) is replaced
    assert pauses.submit() is AdmissionResult.OVERLOADED
    pauses.expire.set()
    if replaced:
        drain.result(WAIT)
    else:
        with pytest.raises(TimeoutError, match="did not drain"):
            drain.result(WAIT)
    assert pauses.submit() is AdmissionResult.OVERLOADED
    pauses.native.resume_queries()
    assert pauses.submit() is AdmissionResult.ACCEPTED
