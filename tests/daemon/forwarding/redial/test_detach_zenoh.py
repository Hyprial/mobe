# Decision record (org-network-membership slice 3, 2026-12-11):
# - Pins explicit detach Zenoh teardown against a live shared transport:
#   in slot mode with preallocated local hold-mode slots (transport
#   configuration), detaching unbinds departed peers, closes old streams and
#   the old Zenoh session, preserves unrelated routes and remaining peer slot
#   mappings, avoids spurious next-tick rebuilds, and removes left tailnet
#   admission; when no transport endpoints remain, explicit detach forces a
#   rebuild with an empty connect set () while keeping the daemon transport and
#   all daemon-local services alive and serving.
# - Pins serialization of detach's Zenoh rebuild + tailnet-forget {left: true}
#   on the existing forwarding-reconcile cadence so a tick becoming ready
#   between them cannot rebind or redial the leaving tailnet's peers.
# - Ordinary forwarding reconcile on a pure shrink keeps its existing no-rebuild
#   behaviour.
# Decision record (S6 slice A2, 2026-12-22):
# - All five tests now run on both python and rust through
#   ``open_transport_session`` (wrapping ``build_native_transport`` in
#   ``TransportSessionAuthority``), using contract ``KeySpace`` ``inbox`` keys
#   for traffic verification and public generation/health/config/peer-update
#   assertions on both transports (retaining the Python native session-identity
#   checks on the python arm).
"""Focused live-session tests for explicit Zenoh detach vs ordinary shrink."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application import DaemonApplication
from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
from mobe.core.app.daemon_wiring import (
    daemon_dependencies as _deep_module_daemon_dependencies,
)
from mobe.core.app.lifecycle.duplicate_watch import DuplicateInstanceWatch
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    DeliveryStatusEndpoint,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    ZenohDeliveryTransport,
    ZenohInboxEndpoint,
    query_delivery_status,
)
from mobe.core.domain.messaging.inbox.tracking.fetch_receipts import FetchReceiptPublisher
from mobe.core.edge.adapters.transport.transport import KeySpace, LivelinessDirectory
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.core.edge.services.forwarding.slots import bind_peer_slot, slot_store_for_app
from mobe.core.edge.services.tailnet import TailnetService, bind
from mobe.core.runtime.ports import LocalReferences, Op, Scope
from mobe.identity import DeviceRecord, write_device_record
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    require_transport_impl,
)
from tests.support.tailnet_membership import FakeMembershipSidecar, member


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(params=IMPLEMENTATIONS)
def impl(request: pytest.FixtureRequest) -> str:
    return require_transport_impl(request.param)


def _record_endpoint_peers(
    transport: TransportSessionAuthority,
) -> list[dict[str, str]]:
    recorded: list[dict[str, str]] = []
    original = transport.set_endpoint_peers

    def spy(peers: dict[str, str]) -> None:
        recorded.append(dict(peers))
        original(peers)

    transport.set_endpoint_peers = spy  # type: ignore[method-assign]
    return recorded


def _eventually(
    check: Callable[[], bool],
    *,
    act: Callable[[], None] | None = None,
    seconds: float = 8.0,
) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if act is not None:
            act()
        if check():
            return True
        time.sleep(0.05)
    return False


class _HoldModeTcpSlot:
    """Loopback TCP slot listener matching Tailcat hold-with-expiry and mapped splice semantics."""

    def __init__(self, *, hold_seconds: float = 0.05) -> None:
        self._hold_seconds = hold_seconds
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self._listener.settimeout(0.05)
        self.port = self._listener.getsockname()[1]
        self.wire_id = f"tcp:127.0.0.1:{self.port}"
        self.endpoint = f"tcp/127.0.0.1:{self.port}"
        self._guard = threading.Lock()
        self._target: tuple[str, int] | None = None
        self._active: set[socket.socket] = set()
        self._closed = threading.Event()
        self.streams_closed = 0
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def bind_target(self, target_endpoint: str) -> None:
        host, port_text = target_endpoint.removeprefix("tcp/").rsplit(":", 1)
        with self._guard:
            self._target = (host, int(port_text))

    def _drop_socket(self, sock: socket.socket) -> None:
        with self._guard:
            self._active.discard(sock)
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def unbind_target(self) -> None:
        with self._guard:
            self._target = None
            sockets = list(self._active)
            self._active.clear()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
            self.streams_closed += 1

    def _hold_and_drop(self, client: socket.socket) -> None:
        self._closed.wait(self._hold_seconds)
        self._drop_socket(client)

    def _accept_loop(self) -> None:
        while not self._closed.is_set():
            try:
                client, _addr = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._guard:
                target = self._target
                if self._closed.is_set():
                    client.close()
                    return
                self._active.add(client)
            if target is None:
                threading.Thread(
                    target=self._hold_and_drop, args=(client,), daemon=True
                ).start()
                continue
            try:
                upstream = socket.create_connection(target, timeout=1.0)
            except OSError:
                self._drop_socket(client)
                continue
            with self._guard:
                if self._closed.is_set() or self._target != target:
                    self._active.discard(client)
                    client.close()
                    upstream.close()
                    continue
                self._active.add(upstream)
            threading.Thread(target=self._pump, args=(client, upstream), daemon=True).start()
            threading.Thread(target=self._pump, args=(upstream, client), daemon=True).start()

    def _pump(self, src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                chunk = src.recv(4096)
                if not chunk:
                    break
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            self._drop_socket(src)

    def close(self) -> None:
        self._closed.set()
        self.unbind_target()
        try:
            self._listener.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)


class _SlotController:
    peers_reported = True

    def __init__(self, slots: list[_HoldModeTcpSlot], peer_targets: dict[str, str]) -> None:
        self._slots_by_wire = {slot.wire_id: slot for slot in slots}
        self._peer_targets = peer_targets
        self.mapped: dict[str, tuple[str, str]] = {}
        self.map_calls: list[tuple[str, str, str]] = []
        self.unmapped: list[str] = []

    def status(self) -> tuple[tuple[str, ...], dict[str, str]]:
        return (), {peer: slot for peer, (_addr, slot) in self.mapped.items()}

    def map_peer(self, peer: str, address: str, slot: str) -> str:
        self.map_calls.append((peer, address, slot))
        self.mapped[peer] = (address, slot)
        proxy = self._slots_by_wire.get(slot)
        target = self._peer_targets.get(peer)
        if proxy is not None and target is not None:
            proxy.bind_target(target)
        return slot

    def unmap_peer(self, peer: str) -> None:
        self.unmapped.append(peer)
        prior = self.mapped.pop(peer, None)
        if prior is not None:
            proxy = self._slots_by_wire.get(prior[1])
            if proxy is not None:
                proxy.unbind_target()

    def close(self) -> None:
        pass


class _SlotForwardingSupervisor:
    def __init__(
        self,
        sidecar: FakeMembershipSidecar,
        backend: ForwardingEndpoints,
    ) -> None:
        self._sidecar = sidecar
        self._backend = backend
        self.state = "running"
        self.failures = 0
        self.current_pid = 12345
        self.last_membership_observation: dict[str, Any] = {}

    def endpoints(self) -> ForwardingEndpoints:
        return self._backend

    def membership_request(
        self, op: str, params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        return self._sidecar.membership_request(op, params, timeout=timeout)

    def close(self) -> None:
        self._backend.close()


def _seed_local_device(
    home: Path,
    *,
    owner: str,
    device_id: str,
    client_public: str,
    server_public: str,
) -> None:
    write_device_record(
        home,
        DeviceRecord(
            device_id=device_id,
            owner=owner,
            server_public=server_public,
            client_public=client_public,
        ),
    )


def _close_app(app: DaemonApplication) -> None:
    transport = app._transport
    app._transport = None
    try:
        app._close()
    finally:
        if transport is not None:
            transport.close()


def _make_slot_app(
    stack: ExitStack,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    impl: str,
    local_id: str,
    owner: str,
    slots: list[_HoldModeTcpSlot],
    peer_targets: dict[str, str],
    sidecar: FakeMembershipSidecar,
    configured: tuple[str, ...] = (),
    discovered: tuple[str, ...] = (),
) -> tuple[DaemonApplication, _SlotController, TransportSessionAuthority, list[dict[str, str]]]:
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    home = tmp_path / f"home-{local_id}"
    _seed_local_device(
        home,
        owner=owner,
        device_id=local_id,
        client_public=sidecar.local["masterPublic"],
        server_public=sidecar.local["serverPublic"],
    )
    endpoints = [slot.endpoint for slot in slots]
    controller = _SlotController(slots, peer_targets)
    backend = ForwardingEndpoints(
        controller,
        slots=lambda: tuple(endpoints),
        slot_transport="tcp",
    )
    backend._slot_ids = {index: slot.wire_id for index, slot in enumerate(slots)}
    supervisor = _SlotForwardingSupervisor(sidecar, backend)
    app = DaemonApplication(
        state_dir=tmp_path / f"state-{local_id}",
        socket_path=tmp_path / f"state-{local_id}/daemon.sock",
        node_id=local_id,
        mobe_home=home,
        owner=owner,
        **_deep_module_daemon_dependencies(),
    )
    stack.callback(_close_app, app)
    app._forwarding_supervisor = supervisor  # type: ignore[assignment]
    app._connect_configured = configured
    app._connect_discovered = discovered
    initial_forwarding = tuple(endpoints)
    initial_connect = configured + initial_forwarding + discovered
    app._forwarding_effective = initial_forwarding
    app._forwarding_dialed = initial_forwarding
    app.zenoh_connect = initial_connect
    transport = open_transport_session(
        impl, listen=(free_endpoint(),), connect=initial_connect
    )
    recorded_peers = _record_endpoint_peers(transport)
    app._transport = transport  # type: ignore[assignment]
    return app, controller, transport, recorded_peers


def test_explicit_detach_slot_mode_closes_old_stream_preserves_unrelated_routes_and_removes_admission(
    impl: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slot-mode detach unbinds left peers, closes old streams/session, keeps unrelated routes, and forgets tailnet."""
    with ExitStack() as stack:
        keys = KeySpace()
        ep_leaving = free_endpoint()
        ep_staying = free_endpoint()
        ep_configured = free_endpoint()
        peer_leaving = open_transport_session(impl, listen=(ep_leaving,))
        stack.callback(peer_leaving.close)
        peer_staying = open_transport_session(impl, listen=(ep_staying,))
        stack.callback(peer_staying.close)
        peer_configured = open_transport_session(impl, listen=(ep_configured,))
        stack.callback(peer_configured.close)
        slots = [_HoldModeTcpSlot() for _ in range(4)]
        for slot in slots:
            stack.callback(slot.close)
        local_id = "node-z"
        owner = "bob@example.com"
        local_row = member(owner, local_id)
        local_row["masterPublic"] = "nodekey:" + "f" * 64
        sidecar = FakeMembershipSidecar(owner=owner, device_id=local_id, local=local_row, now_ms=None)
        leaving_peer = member("alice@example.com", "node-a")
        staying_peer = member("carol@example.com", "node-c")
        sidecar.seed("tn-leaving", authority=leaving_peer, members=[leaving_peer, local_row])
        sidecar.seed("tn-staying", authority=staying_peer, members=[staying_peer, local_row])
        app, controller, transport, recorded_peers = _make_slot_app(
            stack,
            tmp_path,
            monkeypatch,
            impl=impl,
            local_id=local_id,
            owner=owner,
            slots=slots,
            peer_targets={"node-a": ep_leaving, "node-c": ep_staying},
            sidecar=sidecar,
            configured=(ep_configured,),
        )
        assert bind_peer_slot(app, "node-a", leaving_peer["address"]) == 0
        assert bind_peer_slot(app, "node-c", staying_peer["address"]) == 1
        transport.reconfigure_connect(app.zenoh_connect)

        seen_leaving: list[bytes] = []
        seen_staying: list[bytes] = []
        seen_configured: list[bytes] = []
        sub_leaving = transport.subscribe(
            keys.inbox_all("detach-leaving"), lambda sample: seen_leaving.append(sample.payload)
        )
        stack.callback(sub_leaving.close)
        sub_staying = transport.subscribe(
            keys.inbox_all("detach-staying"), lambda sample: seen_staying.append(sample.payload)
        )
        stack.callback(sub_staying.close)
        sub_configured = transport.subscribe(
            keys.inbox_all("detach-configured"), lambda sample: seen_configured.append(sample.payload)
        )
        stack.callback(sub_configured.close)
        assert _eventually(
            lambda: b"before-leave" in seen_leaving,
            act=lambda: peer_leaving.put(keys.inbox("detach-leaving", "x"), b"before-leave"),
        )
        assert _eventually(
            lambda: b"before-stay" in seen_staying,
            act=lambda: peer_staying.put(keys.inbox("detach-staying", "x"), b"before-stay"),
        )
        assert _eventually(
            lambda: b"before-cfg" in seen_configured,
            act=lambda: peer_configured.put(keys.inbox("detach-configured", "x"), b"before-cfg"),
        )

        before_health_gen = transport.session_health()["generation"]
        before_proj_gen = transport.projection().generation
        old_session = transport._native._session if impl == "python" else None
        old_zid = str(old_session.zid()) if old_session is not None else None
        target = bind(Scope(local_scope_id="tn-leaving"))
        app._detach_zenoh_tailnet(target.tailnet_id)
        receipt = TailnetService(home=app.mobe_home, rpc=sidecar.membership_request).leave(
            target,
            "local",
            LocalReferences(other_tailnet_ids=("tn-staying",)),
            Op(operation_id="op-detach-partial"),
        )

        assert receipt.tailnet_unchanged is False
        assert receipt.tailnet_forgotten is True
        assert transport.session_health()["state"] == "open"
        assert transport.session_health()["closed"] is False
        assert transport.session_health()["generation"] > before_health_gen
        assert transport.projection().generation > before_proj_gen
        if impl == "python":
            assert old_session.is_closed() is True
            assert transport._native._session is not None
            assert transport._native._session is not old_session
            assert str(transport._native._session.zid()) != old_zid
            assert transport._native._endpoint_peers == {slots[1].endpoint: "node-c"}
        assert recorded_peers[-1] == {"node-c": slots[1].endpoint}
        assert slots[0].streams_closed > 0
        assert "node-a" in controller.unmapped
        assert controller.mapped == {"node-c": (staying_peer["address"], slots[1].wire_id)}
        assert slot_store_for_app(app).assignments == {"node-c": 1}
        status_after = sidecar.membership_request("membership-status", {})
        assert [row["tailnetId"] for row in status_after["tailnets"]] == ["tn-staying"]

        rebuilt_health_gen = transport.session_health()["generation"]
        rebuilt_proj_gen = transport.projection().generation
        rebuilt_session = transport._native._session if impl == "python" else None
        app._reconcile_forwarding_endpoints()
        assert transport.session_health()["generation"] == rebuilt_health_gen
        assert transport.projection().generation == rebuilt_proj_gen
        if impl == "python":
            assert transport._native._session is rebuilt_session
        assert app._forwarding_status_json()["restartRequired"] is False

        seen_leaving.clear()
        seen_staying.clear()
        seen_configured.clear()
        assert _eventually(
            lambda: b"after-stay" in seen_staying,
            act=lambda: peer_staying.put(keys.inbox("detach-staying", "y"), b"after-stay"),
        )
        assert _eventually(
            lambda: b"after-cfg" in seen_configured,
            act=lambda: peer_configured.put(keys.inbox("detach-configured", "y"), b"after-cfg"),
        )
        peer_leaving.put(keys.inbox("detach-leaving", "y"), b"after-leave")
        time.sleep(0.3)
        assert seen_leaving == []


def test_explicit_detach_slot_mode_last_tailnet_clears_mappings_closes_old_stream_and_forgets_admission(
    impl: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detaching the last tailnet in slot mode clears peer mappings, closes old streams, and drops admission."""
    with ExitStack() as stack:
        keys = KeySpace()
        ep_only = free_endpoint()
        peer_only = open_transport_session(impl, listen=(ep_only,))
        stack.callback(peer_only.close)
        slots = [_HoldModeTcpSlot() for _ in range(4)]
        for slot in slots:
            stack.callback(slot.close)
        local_id = "node-z"
        owner = "bob@example.com"
        local_row = member(owner, local_id)
        local_row["masterPublic"] = "nodekey:" + "f" * 64
        sidecar = FakeMembershipSidecar(owner=owner, device_id=local_id, local=local_row, now_ms=None)
        only_peer = member("alice@example.com", "node-a")
        sidecar.seed("tn-only", authority=only_peer, members=[only_peer, local_row])
        app, controller, transport, recorded_peers = _make_slot_app(
            stack,
            tmp_path,
            monkeypatch,
            impl=impl,
            local_id=local_id,
            owner=owner,
            slots=slots,
            peer_targets={"node-a": ep_only},
            sidecar=sidecar,
        )
        assert bind_peer_slot(app, "node-a", only_peer["address"]) == 0
        transport.reconfigure_connect(app.zenoh_connect)

        seen: list[tuple[str, bytes]] = []
        sub = transport.subscribe(
            keys.inbox_all("detach-only"), lambda sample: seen.append((sample.key, sample.payload))
        )
        stack.callback(sub.close)
        before_key = keys.inbox("detach-only", "x")
        after_key = keys.inbox("detach-only", "y")
        assert _eventually(
            lambda: (before_key, b"before") in seen,
            act=lambda: peer_only.put(before_key, b"before"),
        )

        before_health_gen = transport.session_health()["generation"]
        before_proj_gen = transport.projection().generation
        old_session = transport._native._session if impl == "python" else None
        old_zid = str(old_session.zid()) if old_session is not None else None
        target = bind(Scope(local_scope_id="tn-only"))
        app._detach_zenoh_tailnet(target.tailnet_id)
        receipt = TailnetService(home=app.mobe_home, rpc=sidecar.membership_request).leave(
            target,
            "local",
            LocalReferences(),
            Op(operation_id="op-detach-last-slot"),
        )

        assert receipt.tailnet_unchanged is False
        assert receipt.tailnet_forgotten is True
        assert transport.session_health()["state"] == "open"
        assert transport.session_health()["closed"] is False
        assert transport.session_health()["generation"] > before_health_gen
        assert transport.projection().generation > before_proj_gen
        if impl == "python":
            assert old_session.is_closed() is True
            assert transport._native._session is not old_session
            assert str(transport._native._session.zid()) != old_zid
            assert transport._native._endpoint_peers == {}
        assert recorded_peers[-1] == {}
        assert slots[0].streams_closed > 0
        assert controller.mapped == {}
        assert slot_store_for_app(app).assignments == {}
        assert len(app.zenoh_connect) == len(slots)
        status_after = sidecar.membership_request("membership-status", {})
        assert status_after["tailnets"] == []
        assert status_after["readiness"]["member"] is False

        peer_only.put(after_key, b"after")
        time.sleep(0.3)
        assert not any(
            key == after_key or payload == b"after" for key, payload in seen
        )


class _StaticPresence:
    def __init__(self, *online: str) -> None:
        self._online = set(online)

    def actor_online(self, actor: str) -> bool:
        return actor in self._online

    def online_actors(self) -> set[str]:
        return set(self._online)

    def is_online(self, actor: str) -> bool:
        return actor in self._online


def test_explicit_detach_closes_live_zenoh_session_when_no_transport_endpoints_remain(
    impl: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When connect becomes empty, detach rebuilds with connect=() and keeps daemon-local services alive."""
    with ExitStack() as stack:
        monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
        ep_only = free_endpoint()
        local_listen = free_endpoint()
        peer_only = open_transport_session(impl, listen=(ep_only,))
        stack.callback(peer_only.close)
        local_id = "node-z"
        owner = "bob@example.com"
        local_row = member(owner, local_id)
        local_row["masterPublic"] = "nodekey:" + "f" * 64
        sidecar = FakeMembershipSidecar(owner=owner, device_id=local_id, local=local_row, now_ms=None)
        only_peer = member("alice@example.com", "node-a")
        sidecar.seed("tn-only", authority=only_peer, members=[only_peer, local_row])
        home = tmp_path / "home-empty"
        _seed_local_device(
            home,
            owner=owner,
            device_id=local_id,
            client_public=local_row["masterPublic"],
            server_public=local_row["serverPublic"],
        )
        app = DaemonApplication(
            state_dir=tmp_path / "state-empty",
            socket_path=tmp_path / "state-empty/daemon.sock",
            node_id=local_id,
            mobe_home=home,
            owner=owner,
            **_deep_module_daemon_dependencies(),
        )
        stack.callback(_close_app, app)
        app._connect_configured = ()
        app._connect_discovered = ()
        app._forwarding_effective = (ep_only,)
        app._forwarding_dialed = (ep_only,)
        app.zenoh_connect = (ep_only,)
        transport = open_transport_session(
            impl, listen=(local_listen,), connect=(ep_only,)
        )
        app._transport = transport  # type: ignore[assignment]

        keys = KeySpace()
        inbox = InboxService(tmp_path / "state-empty/local-inbox.sqlite3", MemoryDeliveryTransport(), node_id=local_id)
        stack.callback(inbox.close)
        inbox_endpoint = ZenohInboxEndpoint(transport, inbox, local_id, notice_node=local_id, consume_fetch_receipts=True)
        stack.callback(inbox_endpoint.close)
        app._endpoint = inbox_endpoint
        status_endpoint = DeliveryStatusEndpoint(transport, inbox.delivery_status, holder=local_id)
        stack.callback(status_endpoint.close)
        app._status_endpoint = status_endpoint
        directory = LivelinessDirectory(transport, keys, actor_host_fallback=standalone_actor_host_registry)
        stack.callback(directory.close)
        app._directory = directory
        actor_token = transport.declare_liveliness(keys.actor_liveliness(local_id))
        stack.callback(actor_token.close)
        app._actor_token = actor_token
        dup_events: list[tuple[str, str, dict[str, Any]]] = []
        duplicate_watch = DuplicateInstanceWatch(
            transport,
            local_id,
            "gen-local",
            logger=lambda level, event, **fields: dup_events.append((level, event, fields)),
        )
        stack.callback(duplicate_watch.close)
        app._duplicate_watch = duplicate_watch
        receipt_publisher = FetchReceiptPublisher(
            transport,
            actor_host=app._agent_session_domains.actor_hosts.host_for("fetch-receipts"),
            logger=app._log,
        )
        stack.callback(lambda: receipt_publisher.close(5.0))
        app._fetch_receipt_publisher = receipt_publisher

        seen: list[tuple[str, bytes]] = []
        sub = transport.subscribe(
            keys.inbox_all("detach-empty"), lambda sample: seen.append((sample.key, sample.payload))
        )
        stack.callback(sub.close)
        before_key = keys.inbox("detach-empty", "x")
        after_key = keys.inbox("detach-empty", "y")
        assert _eventually(
            lambda: (before_key, b"before") in seen,
            act=lambda: peer_only.put(before_key, b"before"),
        )

        before_health_gen = transport.session_health()["generation"]
        before_proj_gen = transport.projection().generation
        old_session = transport._native._session if impl == "python" else None
        old_zid = str(old_session.zid()) if old_session is not None else None
        target = bind(Scope(local_scope_id="tn-only"))
        app._detach_zenoh_tailnet(target.tailnet_id)
        receipt = TailnetService(home=app.mobe_home, rpc=sidecar.membership_request).leave(
            target,
            "local",
            LocalReferences(),
            Op(operation_id="op-detach-empty"),
        )

        assert receipt.tailnet_unchanged is False
        assert receipt.tailnet_forgotten is True
        assert app._transport is transport
        assert transport.projection().closed is False
        assert transport.session_health()["state"] == "open"
        assert transport.session_health()["closed"] is False
        assert transport.session_health()["generation"] > before_health_gen
        assert transport.projection().generation > before_proj_gen
        if impl == "python":
            assert old_session.is_closed() is True
            assert transport._native._closed is False
            assert transport._native._session is not old_session
            assert str(transport._native._session.zid()) != old_zid
        assert transport.config.connect == ()
        assert app.zenoh_connect == ()
        assert app._forwarding_dialed == ()
        assert app._forwarding_effective == ()

        peer_only.put(after_key, b"after")
        time.sleep(0.3)
        assert not any(
            key == after_key or payload == b"after" for key, payload in seen
        )

        probe = open_transport_session(impl, connect=(local_listen,))
        stack.callback(probe.close)
        probe_dir = LivelinessDirectory(probe, keys, actor_host_fallback=standalone_actor_host_registry)
        stack.callback(probe_dir.close)
        assert _eventually(lambda: probe_dir.actor_online(local_id))

        probe_actor = "agent:local:probe:worker"
        probe_token = probe.declare_liveliness(keys.actor_liveliness(probe_actor))
        stack.callback(probe_token.close)
        assert _eventually(lambda: directory.actor_online(probe_actor))

        sender_actor = "agent:alice:probe:sender"
        delivered = InboxMessage(
            message_id="msg-after-empty-detach",
            conversation_id="dm:alice:bob",
            sender=sender_actor,
            recipient=local_id,
            payload=b"local-still-served",
            intent="request",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=time.time_ns() // 1_000_000,
        )
        delivery_client = ZenohDeliveryTransport(probe, _StaticPresence(local_id), receipt_timeout=1.5)
        assert _eventually(lambda: bool(delivery_client.deliver(delivered)))
        status_report = query_delivery_status(probe, sender_actor, timeout=1.5)
        assert any(rec.message_id == delivered.message_id for rec in status_report.records)

        peer_watch = DuplicateInstanceWatch(probe, local_id, "gen-peer")
        stack.callback(peer_watch.close)
        assert _eventually(lambda: "gen-peer" in duplicate_watch.status_payload()["meshPeerGenerations"])

        receipt_payloads: list[bytes] = []
        receipt_sub = probe.subscribe(
            keys.fetch_receipt(sender_actor, delivered.message_id),
            lambda sample: receipt_payloads.append(sample.payload),
        )
        stack.callback(receipt_sub.close)
        assert _eventually(
            lambda: b"ack" in receipt_payloads,
            act=lambda: receipt_publisher.submit(
                SimpleNamespace(sender=sender_actor, message_id=delivered.message_id)
            ),
        )


def test_detach_serializes_with_forwarding_cadence_so_tick_between_rebuild_and_forget_cannot_rebind(
    impl: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forwarding tick ready between Zenoh rebuild and tailnet-forget must not rebind or redial."""
    with ExitStack() as stack:
        keys = KeySpace()
        ep_stay = free_endpoint()
        ep_leave = free_endpoint()
        peer_stay = open_transport_session(impl, listen=(ep_stay,))
        stack.callback(peer_stay.close)
        peer_leave = open_transport_session(impl, listen=(ep_leave,))
        stack.callback(peer_leave.close)
        slots = [_HoldModeTcpSlot(), _HoldModeTcpSlot()]
        for slot in slots:
            stack.callback(slot.close)
        local_id = "node-z"
        owner = "bob@example.com"
        local_row = member(owner, local_id)
        local_row["masterPublic"] = "nodekey:" + "f" * 64
        sidecar = FakeMembershipSidecar(owner=owner, device_id=local_id, local=local_row, now_ms=None)
        stay_peer = member("alice@example.com", "node-stay")
        leave_peer = member("carol@example.com", "node-leave")
        sidecar.seed("tn-stay", authority=stay_peer, members=[stay_peer, local_row])
        sidecar.seed("tn-leave", authority=leave_peer, members=[leave_peer, local_row])
        app, controller, transport, recorded_peers = _make_slot_app(
            stack,
            tmp_path,
            monkeypatch,
            impl=impl,
            local_id=local_id,
            owner=owner,
            slots=slots,
            peer_targets={"node-stay": ep_stay, "node-leave": ep_leave},
            sidecar=sidecar,
        )
        assert bind_peer_slot(app, "node-stay", stay_peer["address"]) == 0
        assert bind_peer_slot(app, "node-leave", leave_peer["address"]) == 1
        transport.reconfigure_connect(app.zenoh_connect)

        cadence = app._ensure_forwarding_cadence(require_supervisor=False)
        assert cadence is not None
        controller.map_calls.clear()
        tick_submitted = threading.Event()
        raw_rpc = sidecar.membership_request

        def raced_rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
            if op == "tailnet-forget":
                cadence.submit(app._forwarding_reconcile_requests.observation())
                tick_submitted.set()
                time.sleep(0.25)
            return raw_rpc(op, params, timeout=timeout)

        target = bind(Scope(local_scope_id="tn-leave"))
        leave_service = TailnetService(home=app.mobe_home, rpc=raced_rpc)

        def run_detach():
            app._detach_zenoh_tailnet(target.tailnet_id)
            return leave_service.leave(
                target,
                "local",
                LocalReferences(),
                Op(operation_id="op-detach-race"),
            )

        runner = getattr(app, "_run_forwarding_detach", None)
        receipt = runner(run_detach, tailnetId="tn-leave") if callable(runner) else run_detach()

        assert tick_submitted.is_set()
        assert receipt.tailnet_unchanged is False
        assert receipt.tailnet_forgotten is True
        assert _eventually(
            lambda: not cadence.projection().active and cadence.projection().completed >= 2
        )
        assert [peer for peer, _addr, _slot in controller.map_calls if peer == "node-leave"] == []
        assert set(controller.mapped) == {"node-stay"}
        assert set(slot_store_for_app(app).assignments) == {"node-stay"}
        assert set(recorded_peers[-1]) == {"node-stay"}
        if impl == "python":
            assert set(transport._native._endpoint_peers.values()) == {"node-stay"}

        seen_stay: list[bytes] = []
        seen_leave: list[bytes] = []
        sub_stay = transport.subscribe(
            keys.inbox_all("detach-race-stay"), lambda sample: seen_stay.append(sample.payload)
        )
        sub_leave = transport.subscribe(
            keys.inbox_all("detach-race-leave"), lambda sample: seen_leave.append(sample.payload)
        )
        stack.callback(sub_stay.close)
        stack.callback(sub_leave.close)
        assert _eventually(
            lambda: b"stay-after" in seen_stay,
            act=lambda: peer_stay.put(keys.inbox("detach-race-stay", "m"), b"stay-after"),
        )
        peer_leave.put(keys.inbox("detach-race-leave", "m"), b"leave-after")
        time.sleep(0.3)
        assert seen_leave == []


def test_ordinary_reconcile_pure_shrink_keeps_live_zenoh_session_open(
    impl: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordinary reconcile on pure shrink must not close or rebuild the live Zenoh session."""
    with ExitStack() as stack:
        slots = [_HoldModeTcpSlot()]
        for slot in slots:
            stack.callback(slot.close)
        local_id = "node-z"
        owner = "bob@example.com"
        local_row = member(owner, local_id)
        sidecar = FakeMembershipSidecar(owner=owner, device_id=local_id, local=local_row, now_ms=None)
        app, _controller, transport, _recorded_peers = _make_slot_app(
            stack,
            tmp_path,
            monkeypatch,
            impl=impl,
            local_id=local_id,
            owner=owner,
            slots=slots,
            peer_targets={},
            sidecar=sidecar,
        )
        before_health_gen = transport.session_health()["generation"]
        before_proj_gen = transport.projection().generation
        old_session = transport._native._session if impl == "python" else None
        old_zid = str(old_session.zid()) if old_session is not None else None
        expected_dialed = app._forwarding_dialed
        app._forwarding_supervisor._backend._slot_ids.clear()

        app._reconcile_forwarding_endpoints()

        assert transport.session_health()["closed"] is False
        assert transport.session_health()["generation"] == before_health_gen
        assert transport.projection().generation == before_proj_gen
        if impl == "python":
            assert old_session.is_closed() is False
            assert transport._native._session is old_session
            assert str(transport._native._session.zid()) == old_zid
        assert app._forwarding_dialed == expected_dialed
