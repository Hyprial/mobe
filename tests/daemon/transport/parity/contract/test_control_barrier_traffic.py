"""Sends and queries beside a reconfigure (#2144), on both transports.

Decision record (file header; no inline comments by repository rule):
- ``a`` dials ``b``, so replacing a's session with the same endpoint connects it
  again at once. ``admitted`` is set when a's authority has taken over a
  reconfigure: what a test does after it really happens during the reconfigure.
  ``synced`` returns when both sides see every declaration the other made before.
- ``sent``, ``asked`` and ``receipt`` name keys of the families that the wire
  contract gives to a put, a query with a payload and a get.
- Tests that need the inside of the Python transport are in
  tests/daemon/transport/reconfigure/test_zenoh_reconfigure.py.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from mobe.core.edge.adapters.transport.transport import session_recovery
from mobe.core.edge.adapters.transport.transport.session_actor import Reconfigure
from mobe.core.runtime.ports import KeySpace

from ..support import unique_actor, wait_until

WAIT = 20


class Mesh:
    def __init__(self, linked) -> None:
        self.endpoint = linked.endpoint
        self.b, self.a = linked.owner, linked.peer
        self.native = self.a._native
        self.keys, self.actor = KeySpace(), unique_actor("barrier")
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

    def sent(self, tag: str) -> str:
        return self.keys.inbox(self.actor, tag)

    def asked(self, tag: str) -> str:
        return f"{self.keys.prefix}/feed-read/{self.keys.encode_identity(f'{self.actor}.{tag}')}"

    def receipt(self, tag: str) -> str:
        return self.keys.custody_receipt(self.actor, tag)

    def event(self) -> Event:
        self.releases.append(Event())
        return self.releases[-1]

    def rebuild(self):
        return self.call(self.a.reconfigure_connect, (self.endpoint,))

    def synced(self) -> None:
        for owner, other, tag in ((self.a, self.b, "from-a"), (self.b, self.a, "from-b")):
            key = self.receipt(tag)
            owner.declare_queryable(key, lambda _selector: b"yes")
            assert wait_until(lambda other=other, key=key: bool(other.get(key, timeout=0.2)))

    def close(self) -> None:
        for release in self.releases:
            release.set()
        self.pool.shutdown(wait=True)


@pytest.fixture
def mesh(linked) -> Iterator[Mesh]:
    rig = Mesh(linked)
    try:
        yield rig
    finally:
        rig.close()


@pytest.mark.parametrize("mutual", [False, True], ids=["direct", "through-a-mutual-query"])
def test_a_handler_can_send_while_its_session_is_being_reconfigured(mesh: Mesh, mutual: bool) -> None:
    entered, said = mesh.event(), Event()
    mesh.b.subscribe(mesh.sent("said"), lambda sample: said.set() if sample.payload == b"from-handler" else None)

    def answer(selector: str, _payload: bytes | None):
        entered.set()
        assert mesh.admitted.wait(WAIT)
        mesh.a.put(mesh.sent("said"), b"from-handler")
        yield selector, b"answered"

    def relay(selector: str, payload: bytes | None):
        for sample in mesh.b.query(mesh.asked("a"), payload or b"", timeout=8.0):
            yield selector, sample.payload

    mesh.a.declare_query_handler(mesh.asked("a"), answer)
    mesh.b.declare_query_handler(mesh.asked("b"), relay)
    mesh.synced()
    asking = (mesh.a.query, mesh.asked("b")) if mutual else (mesh.b.query, mesh.asked("a"))
    asked = mesh.call(*asking, b"question", timeout=9.0)
    assert entered.wait(WAIT)
    rebuild = mesh.rebuild()
    rebuild.result(WAIT)
    assert [sample.payload for sample in asked.result(WAIT)] == [b"answered"]
    assert said.wait(WAIT)


def test_traffic_during_the_replay_reaches_the_new_session(mesh: Mesh) -> None:
    received: list[bytes] = []
    entered, release = mesh.event(), mesh.event()
    mesh.b.subscribe(mesh.sent("order"), lambda sample: received.append(sample.payload))
    mesh.b.declare_queryable(mesh.receipt("ready"), lambda _selector: b"yes")
    mesh.synced()

    def hook() -> None:
        entered.set()
        assert release.wait(WAIT)

    mesh.a.on_rebuild(hook)
    mesh.a.put(mesh.sent("order"), b"before")
    assert wait_until(lambda: received == [b"before"])
    rebuild = mesh.rebuild()
    assert entered.wait(WAIT)
    sending = mesh.call(mesh.a.put, mesh.sent("order"), b"during")
    asking = mesh.call(mesh.a.get, mesh.receipt("ready"), timeout=5.0)
    time.sleep(1.0)
    assert not sending.done() and not asking.done()
    release.set()
    rebuild.result(WAIT)
    sending.result(WAIT)
    assert [sample.payload for sample in asking.result(WAIT)] == [b"yes"]
    mesh.a.put(mesh.sent("order"), b"after")
    assert wait_until(lambda: len(received) == 3)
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

    mesh.b.declare_query_handler(mesh.asked("first"), first)
    mesh.b.declare_query_handler(mesh.asked("slow"), slow)
    mesh.synced()
    earlier = mesh.call(mesh.a.query, mesh.asked("first"), b"question", timeout=2.0 * WAIT)
    assert holding.wait(WAIT)
    rebuild = mesh.rebuild()
    assert mesh.admitted.wait(WAIT)
    asked = mesh.call(mesh.a.query, mesh.asked("slow"), b"question", timeout=2.0 * WAIT)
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


@pytest.mark.parametrize("kind", ["put", "get"])
def test_an_operation_held_before_the_native_call_never_reports_success(mesh: Mesh, monkeypatch, kind: str) -> None:
    entered, release = mesh.event(), mesh.event()
    mesh.b.declare_queryable(mesh.receipt("ready"), lambda _selector: b"yes")
    mesh.synced()
    original = getattr(mesh.native, kind)

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(WAIT)
        return original(*args, **kwargs)

    monkeypatch.setattr(mesh.native, kind, held)
    running = mesh.call(mesh.a.put, mesh.sent("x"), b"x") if kind == "put" else mesh.call(mesh.a.get, mesh.receipt("ready"))
    assert entered.wait(WAIT)
    mesh.rebuild().result(WAIT)
    release.set()
    with pytest.raises(TimeoutError, match="session was replaced"):
        running.result(WAIT)
