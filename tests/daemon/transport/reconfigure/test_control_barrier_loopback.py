"""Reconfigure beside running sends and queries (#2144), on real zenoh loopback sessions.

``a`` dials ``b``, so replacing a's session with the same endpoint connects it
again at once. ``synced`` returns when both sides see every declaration the
other made before. Tests that hold on both transports are in
tests/daemon/transport/parity/contract/test_control_barrier_traffic.py.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.transport.transport import ZenohConfig, ZenohTransport, session_recovery
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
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
