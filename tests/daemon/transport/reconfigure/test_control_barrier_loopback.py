"""Reconfigure beside running sends and queries (#2144), on real zenoh loopback sessions.

``a`` dials ``b``, so replacing a's session with the same endpoint connects it
again at once. ``admitted`` is set when a's authority has taken over a
reconfigure: what a test does after it really happens during the reconfigure.
``synced`` returns when both sides see every declaration the other made before.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport import ZenohConfig, ZenohTransport, session_recovery
from mobe.core.edge.adapters.transport.transport.session_actor import (
    Reconfigure,
    TransportSessionAuthority,
)
from mobe.core.edge.adapters.transport.transport.session_recovery import reopen_native_once
from mobe.core.edge.adapters.transport.transport.zenoh import transport as transport_module

WAIT = 20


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
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.endpoint = f"tcp/127.0.0.1:{probe.getsockname()[1]}"
        self.b = _authority(ZenohConfig(listen=(self.endpoint,)))
        self.a = _authority(ZenohConfig(connect=(self.endpoint,)))
        self.native = self.a._native
        self.admitted = Event()
        self.pool = ThreadPoolExecutor(8)
        self.call = self.pool.submit
        self.releases: list[Event] = []
        original = self.a._pump

        def pump() -> None:
            original()
            commands = (*self.a._deferred, *self.a._active.values())
            if any(isinstance(command.payload, Reconfigure) for command in commands):
                self.admitted.set()

        self.a._pump = pump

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


@pytest.mark.parametrize("mutual", [False, True], ids=["direct", "through-a-mutual-query"])
def test_a_handler_can_send_while_its_session_is_being_reconfigured(mesh: Mesh, mutual: bool) -> None:
    entered, said = mesh.event(), Event()
    mesh.b.subscribe("barrier/said", lambda sample: said.set() if sample.payload == b"from-handler" else None)

    def answer(selector: str, _payload: bytes | None):
        entered.set()
        assert mesh.admitted.wait(WAIT)
        mesh.a.put("barrier/said", b"from-handler")
        yield selector, b"answered"

    def relay(selector: str, payload: bytes | None):
        for sample in mesh.b.query("barrier/a", payload or b"", timeout=8.0):
            yield selector, sample.payload

    mesh.a.declare_query_handler("barrier/a", answer)
    mesh.b.declare_query_handler("barrier/b", relay)
    mesh.synced()
    asking = (mesh.a.query, "barrier/b") if mutual else (mesh.b.query, "barrier/a")
    asked = mesh.call(*asking, b"question", timeout=9.0)
    assert entered.wait(WAIT)
    rebuild = mesh.rebuild()
    rebuild.result(WAIT)
    assert [sample.payload for sample in asked.result(WAIT)] == [b"answered"]
    assert said.wait(WAIT)


def test_traffic_during_the_replay_reaches_the_new_session(mesh: Mesh) -> None:
    received: list[bytes] = []
    entered, release = mesh.event(), mesh.event()
    mesh.b.subscribe("barrier/order", lambda sample: received.append(sample.payload))
    mesh.b.declare_queryable("barrier/ready", lambda _selector: b"yes")
    mesh.synced()

    def hook() -> None:
        entered.set()
        assert release.wait(WAIT)

    mesh.a.on_rebuild(hook)
    mesh.a.put("barrier/order", b"before")
    assert _until(lambda: received == [b"before"])
    rebuild = mesh.rebuild()
    assert entered.wait(WAIT)
    sending = mesh.call(mesh.a.put, "barrier/order", b"during")
    asking = mesh.call(mesh.a.get, "barrier/ready", timeout=5.0)
    time.sleep(1.0)
    assert not sending.done() and not asking.done()
    release.set()
    rebuild.result(WAIT)
    sending.result(WAIT)
    assert [sample.payload for sample in asking.result(WAIT)] == [b"yes"]
    mesh.a.put("barrier/order", b"after")
    assert _until(lambda: len(received) == 3)
    assert received == [b"before", b"during", b"after"]


@pytest.mark.parametrize("answers", [True, False], ids=["answers-late", "never-answers"])
def test_a_query_asked_after_a_reconfigure_was_admitted(mesh: Mesh, monkeypatch, answers: bool) -> None:
    """``first`` keeps the reconfigure waiting until the later query is with its peer."""

    monkeypatch.setattr(session_recovery, "ACCEPTED_TRAFFIC_WAIT_SECONDS", 3.0 * WAIT, raising=False)
    holding, release, entered, never = (mesh.event() for _ in range(4))

    def first(selector: str, _payload: bytes | None):
        holding.set()
        assert release.wait(2 * WAIT)
        yield selector, b"first"

    def slow(selector: str, _payload: bytes | None):
        entered.set()
        never.wait(0.1 if answers else 2 * WAIT)
        yield selector, b"late"

    mesh.b.declare_query_handler("barrier/first", first)
    mesh.b.declare_query_handler("barrier/slow", slow)
    mesh.synced()
    earlier = mesh.call(mesh.a.query, "barrier/first", b"question", timeout=2.0 * WAIT)
    assert holding.wait(WAIT)
    rebuild = mesh.rebuild()
    assert mesh.admitted.wait(WAIT)
    asked = mesh.call(mesh.a.query, "barrier/slow", b"question", timeout=2.0 * WAIT)
    assert entered.wait(WAIT)
    if answers:
        assert [sample.payload for sample in asked.result(WAIT)] == [b"late"]
    assert not rebuild.done()
    release.set()
    assert [sample.payload for sample in earlier.result(WAIT)] == [b"first"]
    rebuild.result(WAIT)
    if not answers:
        with pytest.raises(TimeoutError, match="session was replaced"):
            asked.result(3 * WAIT)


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


@pytest.mark.parametrize("kind", ["put", "get"])
def test_an_operation_held_before_the_native_call_never_reports_success(mesh: Mesh, monkeypatch, kind: str) -> None:
    entered, release = mesh.event(), mesh.event()
    mesh.b.declare_queryable("barrier/ready", lambda _selector: b"yes")
    mesh.synced()
    original = getattr(mesh.native, kind)

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(WAIT)
        return original(*args, **kwargs)

    monkeypatch.setattr(mesh.native, kind, held)
    running = mesh.call(mesh.a.put, "barrier/x", b"x") if kind == "put" else mesh.call(mesh.a.get, "barrier/ready")
    assert entered.wait(WAIT)
    mesh.rebuild().result(WAIT)
    release.set()
    with pytest.raises(TimeoutError, match="session was replaced"):
        running.result(WAIT)


@pytest.mark.parametrize("all_replies", [False, True])
def test_a_query_for_a_local_key_during_the_drain_is_complete_or_times_out(
    mesh: Mesh, monkeypatch, all_replies: bool,
) -> None:
    entered, release = mesh.event(), mesh.event()

    def hold(selector: str, _payload: bytes | None):
        entered.set()
        assert release.wait(WAIT)
        yield selector, b"held"

    mesh.a.declare_query_handler("barrier/hold", hold)
    mesh.a.declare_queryable("barrier/local", lambda _selector: b"local")
    mesh.synced()
    holding = mesh.call(mesh.b.query, "barrier/hold", b"question", timeout=9.0)
    assert entered.wait(WAIT)
    inside = mesh.event()
    original = mesh.native.get

    def get(*args, **kwargs):
        inside.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(mesh.native, "get", get)
    rebuild = mesh.rebuild()
    assert _until(mesh.refusing)
    asked = mesh.call(mesh.a.get, "barrier/local", timeout=1.0, all_replies=all_replies)
    assert inside.wait(WAIT)
    wait([asked], timeout=2.0)
    release.set()
    rebuild.result(WAIT)
    assert [sample.payload for sample in holding.result(WAIT)] == [b"held"]
    try:
        payloads = [sample.payload for sample in asked.result(WAIT)]
    except TimeoutError:
        return
    assert payloads == [b"local"]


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
