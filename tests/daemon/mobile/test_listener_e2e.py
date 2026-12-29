"""End-to-end stream tests for MobileAdmissionServer over local IPC and PROXY v2."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import ipaddress
import os
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.inbox_surface.groups.requests import group_log
from mobe.core.app.composition.conversations.placement import OwnerHomePlacement
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.messaging.conversations.groups import (
    CLASS_SYSTEM,
    EVENT_CREATED,
    GroupEntry,
    GroupMember,
    SystemEvent,
)
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.api.request_catalog.mobile.codec import derive_target_host, parse_pairing_code
from mobe.core.edge.api.request_catalog.mobile.listener import (
    MobileAdmissionServer,
    mobile_ingress_socket_path,
)
from mobe.core.edge.api.request_catalog.mobile.wire import WIRE_PROTOCOL, read_frame, write_frame
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.edge.services.orgfs_web.webserver.interface import PROXY_V2_IDENTITY_TLV_TYPE
from mobe.kernel import canonical_user_uri, connect_local_ipc, ipc_errors
from tests.support.runtime._tmp import mobe_test_tmp_root

from .support import (
    CLIENT_PUBLIC_A,
    CLIENT_PUBLIC_B,
    FakeClock,
    FakeDaemonApp,
    FakeForwardingSupervisor,
    TEST_ISSUER,
    TEST_OWNER,
    TEST_USER_ID,
    VECTOR_ADDRESS,
    VECTOR_SERVER_PUBLIC,
    bind_home_identity,
)

_PROXY_V2_SIG = b"\r\n\r\n\x00\r\nQUIT\n"
GROUP_ID = "g." + ("a" * 26)
DIRECT_ID = "c." + ("b" * 26)
OP_KEY_SEND = "op_send_" + ("1" * 24)
OP_KEY_POST = "op_post_" + ("2" * 24)


def _build_proxy_v2(
    peer_public: str | None = CLIENT_PUBLIC_A,
    *,
    command: int = 0x1,
    raw_tlv_value: bytes | None = None,
) -> bytes:
    src = ipaddress.IPv6Address("fd7a:115c:a1e0::1").packed
    dst = ipaddress.IPv6Address("fd7a:115c:a1e0::2").packed
    addr = src + dst + (42000).to_bytes(2, "big") + (7448).to_bytes(2, "big")
    val = raw_tlv_value if raw_tlv_value is not None else (None if peer_public is None else peer_public.encode("utf-8"))
    tlv = b"" if val is None else bytes([PROXY_V2_IDENTITY_TLV_TYPE]) + len(val).to_bytes(2, "big") + val
    payload = addr + tlv
    return _PROXY_V2_SIG + bytes([(0x2 << 4) | command, 0x21]) + len(payload).to_bytes(2, "big") + payload


def _req_id(prefix: str, tag: int) -> str:
    return f"{prefix}_{tag:022d}"


def _dial(sock_path: Path, peer_public: str | None = CLIENT_PUBLIC_A, **kw: Any) -> Any:
    stream = connect_local_ipc(sock_path, timeout=3.0)
    stream.settimeout(3.0)
    stream.sendall(_build_proxy_v2(peer_public, **kw))
    return stream


def _exchange(sock_path: Path, frame: dict[str, Any], peer: str = CLIENT_PUBLIC_A) -> tuple[Any, Any]:
    with _dial(sock_path, peer) as conn:
        write_frame(conn, frame)
        return read_frame(conn), read_frame(conn)


def _pair_msg(tag: int, target_host: str, secret: str, cp: str = CLIENT_PUBLIC_A, name: str = "Phone A") -> dict[str, Any]:
    return {
        "wire": WIRE_PROTOCOL, "type": "pair", "requestId": _req_id("p", tag),
        "targetHost": target_host, "secret": secret,
        "clientPublic": cp, "installationName": name, "interfaceVersion": 1,
    }


def _status_msg(tag: int, target_host: str, secret: str, cp: str = CLIENT_PUBLIC_A) -> dict[str, Any]:
    return {
        "wire": WIRE_PROTOCOL, "type": "pair-status", "requestId": _req_id("p", tag),
        "targetHost": target_host, "secret": secret, "clientPublic": cp, "interfaceVersion": 1,
    }


def _hello_msg(tag: int, target_host: str, bearer: str, ver: int = 1) -> dict[str, Any]:
    return {
        "wire": f"mobe-mobile/{ver}", "type": "hello", "requestId": _req_id("h", tag),
        "interfaceVersion": ver, "targetHost": target_host, "bearer": bearer,
    }


def _rpc_msg(
    tag: int, method: str, params: dict[str, Any], *, rev: str | None = None, op_key: str | None = None
) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "wire": WIRE_PROTOCOL, "type": "request", "requestId": _req_id("r", tag), "method": method, "params": params,
    }
    if rev is not None:
        frame["revision"] = rev
    if op_key is not None:
        frame["operationKey"] = op_key
    return frame


def _pair_over_wire(app: Any, sock_path: Path, target_host: str, tag_base: int = 1) -> str:
    created = METHOD_REGISTRY.invoke(app, "mobile.pair.create", {})
    secret = parse_pairing_code(created["pairingCode"]).secret
    resp, eof = _exchange(sock_path, _pair_msg(tag_base, target_host, secret))
    assert resp["ok"] is True and eof is None
    METHOD_REGISTRY.invoke(app, "mobile.pair.confirm", {"clientPublic": CLIENT_PUBLIC_A})
    issued, eof2 = _exchange(sock_path, _status_msg(tag_base + 1, target_host, secret))
    assert issued["ok"] is True and isinstance(issued["bearer"], str) and eof2 is None
    return issued["bearer"]


class _RpcCapableFakeApp(FakeDaemonApp):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.inbox_service_ready = True
        self.node_id = "node-mobile-e2e"
        self.agents = None
        self.invocations: list[tuple[str, dict[str, Any]]] = []
        owner_uri = canonical_user_uri(self.owner or "")
        self._conversation_placement = OwnerHomePlacement(self, fs=LocalOrgFs(author=owner_uri, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
        owner_member = GroupMember(owner_uri, "user", self.owner or "", True, 1_700_000_000_000, owner_uri)
        group_log(self).append(
            GROUP_ID,
            [
                GroupEntry(
                    "e-e2e-create", GROUP_ID, CLASS_SYSTEM, owner_uri, 1_700_000_000_000, 1_700_000_000_000,
                    self.node_id, system=SystemEvent(EVENT_CREATED, owner_uri, owner_member, "E2E Group"),
                )
            ],
        )

    def _history_caller(self, method: str, params: dict[str, Any], _trusted_origin: str | None) -> Any:
        self.invocations.append((method, dict(params)))
        return SimpleNamespace(subject=params["from"])

    def handle(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.invocations.append((method, dict(params)))
        assert method == "ping"
        return {"running": True, "version": "0.5.5.5", "phase": "reconciled"}

    def list_conversations(self, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.invocations.append((method, dict(params)))
        return {"ok": True, "participant": params["from"], "conversations": [], "nextCursor": None}

    def get_conversation(self, params: dict[str, Any], *, trusted_origin: str | None = None) -> dict[str, Any]:
        from mobe.core.app.application.messaging.inbox_surface.groups import get_group

        return get_group(self, params, trusted_origin=trusted_origin)

    def read_conversation_history(self, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.invocations.append((method, dict(params)))
        return {
            "ok": True, "conversationId": params["conversationId"],
            "entries": [], "nextCursor": None, "legacyConversationId": None,
        }

    def submit_message(self, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.invocations.append((method, dict(params)))
        conv_id = params.get("conversationId", DIRECT_ID)
        target = params["to"][0] if "to" in params else conv_id
        return {
            "ok": True, "actingPrincipal": canonical_user_uri(self.owner or ""),
            "operationId": params["idempotencyKey"], "conversationId": conv_id, "messageId": "m_test_1",
            "deliveries": [
                {"target": target, "messageId": "m_test_1", "conversationId": conv_id, "accepted": True, "queued": False}
            ],
        }

    def lookup_message_by_key(self, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.invocations.append((method, dict(params)))
        return {"status": "accepted", "commandId": "cmd_1", "conversationId": DIRECT_ID, "messageId": "m_test_1"}


def _ready_server(tmp_path: Path) -> tuple[_RpcCapableFakeApp, MobileAdmissionServer, Path, str]:
    owner_uid = bind_home_identity(tmp_path)
    app = _RpcCapableFakeApp(
        mobe_home=tmp_path,
        forwarding_supervisor=FakeForwardingSupervisor(
            server_public=VECTOR_SERVER_PUBLIC, address=VECTOR_ADDRESS
        ),
    )
    sock_path = mobile_ingress_socket_path(tmp_path)
    server = MobileAdmissionServer(app, socket_path=sock_path, handshake_timeout=2.0, idle_timeout=5.0)
    assert server.start() is True
    return app, server, server.socket_path, derive_target_host(owner_uid, VECTOR_SERVER_PUBLIC)


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="mobe-m-", dir=mobe_test_tmp_root()) as raw:
        yield Path(raw)


def _assert_closed_without_frame(stream: Any) -> None:
    try:
        assert stream.recv(1) == b""
    except (ConnectionResetError, BrokenPipeError):
        return


def test_proxy_v2_missing_or_malformed_closes_stream_without_frame(short_tmp: Path) -> None:
    _app, server, sock_path, _th = _ready_server(short_tmp)
    try:
        if os.name == "posix":
            assert stat.S_IMODE(sock_path.parent.stat().st_mode) == 0o700

        with connect_local_ipc(sock_path, timeout=2.0) as raw:
            raw.settimeout(2.0)
            write_frame(raw, _hello_msg(1, "h." + ("a" * 26), "A" * 43))
            _assert_closed_without_frame(raw)

        for header in (
            _build_proxy_v2(CLIENT_PUBLIC_A, command=0x0),
            _build_proxy_v2(None),
            _build_proxy_v2(raw_tlv_value=b"not-a-nodekey"),
            _build_proxy_v2(raw_tlv_value=b"\xff\xfe"),
        ):
            with connect_local_ipc(sock_path, timeout=2.0) as conn:
                conn.settimeout(2.0)
                conn.sendall(header)
                _assert_closed_without_frame(conn)
    finally:
        server.close()


def test_pairing_stream_e2e_lifecycle_hijack_and_rate_limit(short_tmp: Path) -> None:
    app, server, sock_path, target_host = _ready_server(short_tmp)
    try:
        created = METHOD_REGISTRY.invoke(app, "mobile.pair.create", {})
        secret = parse_pairing_code(created["pairingCode"]).secret

        bad_host, eof = _exchange(sock_path, _pair_msg(1, "h." + ("a" * 26), secret))
        assert bad_host["code"] == ipc_errors.TARGET_NOT_FOUND and bad_host["data"] == {"reason": "target-mismatch"}
        assert eof is None

        bad_tun, _ = _exchange(sock_path, _pair_msg(2, target_host, secret), peer=CLIENT_PUBLIC_B)
        assert bad_tun["code"] == ipc_errors.CALLER_NOT_AUTHORIZED and bad_tun["data"] == {"reason": "tunnel-mismatch"}

        pending, eof2 = _exchange(sock_path, _pair_msg(3, target_host, secret))
        assert pending["ok"] is True and pending["type"] == "pair-response"
        assert pending["status"] == "pending" and "bearer" not in pending and eof2 is None

        hijack, _ = _exchange(sock_path, _pair_msg(4, target_host, secret, CLIENT_PUBLIC_B, "Phone B"), peer=CLIENT_PUBLIC_B)
        assert hijack["code"] == ipc_errors.CALLER_NOT_AUTHORIZED and hijack["data"] == {"reason": "tunnel-mismatch"}

        METHOD_REGISTRY.invoke(app, "mobile.pair.confirm", {"clientPublic": CLIENT_PUBLIC_A})
        issued, eof3 = _exchange(sock_path, _status_msg(5, target_host, secret))
        assert issued["ok"] is True and issued["status"] == "confirmed" and isinstance(issued["bearer"], str) and eof3 is None

        replay, _ = _exchange(sock_path, _status_msg(6, target_host, secret))
        assert replay["code"] == ipc_errors.PREVIEW_EXPIRED and replay["data"] == {"reason": "pairing-expired"}

        METHOD_REGISTRY.invoke(app, "mobile.pair.create", {})
        for idx in range(5):
            bad, _ = _exchange(sock_path, _pair_msg(10 + idx, target_host, "X" * 43))
            assert bad["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        limited, _ = _exchange(sock_path, _pair_msg(20, target_host, "X" * 43))
        assert limited["code"] == ipc_errors.RATE_LIMITED
    finally:
        server.close()


def test_authenticated_rpc_stream_all_methods_security_and_live_revoke(short_tmp: Path) -> None:
    app, server, sock_path, target_host = _ready_server(short_tmp)
    try:
        bearer = _pair_over_wire(app, sock_path, target_host, tag_base=1)
        with _dial(sock_path, CLIENT_PUBLIC_A) as s:
            write_frame(s, _hello_msg(1, target_host, bearer))
            hello_ok = read_frame(s)
            assert hello_ok is not None and hello_ok["ok"] is True and hello_ok["type"] == "hello-ok"
            assert hello_ok["verifiedWrites"] == ["conversations.post", "message.send"]
            revs = {entry["name"]: entry["revision"] for entry in hello_ok["methods"]}
            assert len(revs) == 8

            rpc_calls = [
                ("daemon.status", {}, None, None),
                ("conversations.list", {"limit": 10}, None, None),
                ("conversations.get", {"conversationId": GROUP_ID}, None, None),
                ("conversations.history", {"conversationId": DIRECT_ID}, None, None),
                (
                    "message.send",
                    {"to": ["agent:alice:box:helper"], "message": "hi", "summary": "greet", "idempotencyKey": OP_KEY_SEND},
                    revs["message.send"], OP_KEY_SEND,
                ),
                (
                    "conversations.post",
                    {"conversationId": GROUP_ID, "message": "post", "summary": "update", "idempotencyKey": OP_KEY_POST},
                    revs["conversations.post"], OP_KEY_POST,
                ),
                ("message.send.key_lookup", {"operationKey": OP_KEY_SEND}, None, None),
            ]
            replies: dict[str, dict[str, Any]] = {}
            for idx, (method, params, rev, op_key) in enumerate(rpc_calls, start=1):
                write_frame(s, _rpc_msg(idx, method, params, rev=rev, op_key=op_key))
                reply = read_frame(s)
                assert reply is not None and reply["ok"] is True and reply["dispatch"] == "dispatched"
                replies[method] = reply

            expected_uri = canonical_user_uri(TEST_OWNER)
            assert replies["conversations.get"]["result"]["conversationId"] == GROUP_ID
            assert replies["conversations.get"]["result"]["self"] == expected_uri
            by_method = {m: p for m, p in app.invocations}
            assert by_method["conversations.get"]["from"] == expected_uri
            assert by_method["conversations.list"]["from"] == expected_uri
            assert by_method["conversations.history"]["from"] == expected_uri
            assert by_method["message.send.key_lookup"]["actor"] == expected_uri

            for forbidden in (
                "message.query",
                "conversations.create",
                "conversations.members.add",
                "conversations.members.remove",
                "agent.list",
                "auth.logout",
                "mobile.pair.create",
                "message.read_body",
                "attachments.get",
            ):
                write_frame(s, _rpc_msg(30, forbidden, {}))
                denied = read_frame(s)
                assert denied["code"] == ipc_errors.METHOD_NOT_FOUND and denied["data"] is None

            for bad_field in ("actor", "from", "onBehalfOf", "owner"):
                write_frame(s, _rpc_msg(40, "conversations.list", {bad_field: "user:evil"}))
                rejected = read_frame(s)
                assert rejected["code"] == ipc_errors.INVALID_ARGUMENT and rejected["data"] == {"field": bad_field}

            before_count = len(app.invocations)
            write_frame(s, _rpc_msg(
                50, "message.send",
                {"to": ["agent:alice:box:helper"], "message": "blocked", "summary": "s", "idempotencyKey": OP_KEY_SEND},
                rev="sha256:" + ("f" * 64), op_key=OP_KEY_SEND,
            ))
            skew = read_frame(s)
            assert skew["code"] == ipc_errors.VERSION_MISMATCH and len(app.invocations) == before_count

            METHOD_REGISTRY.invoke(app, "mobile.pair.revoke", {"clientPublic": CLIENT_PUBLIC_A})
            write_frame(s, _rpc_msg(60, "daemon.status", {}))
            revoked = read_frame(s)
            assert revoked["code"] == ipc_errors.CALLER_NOT_AUTHORIZED and revoked["data"] == {"reason": "binding-revoked"}

        v2_err, v2_eof = _exchange(sock_path, _hello_msg(99, target_host, bearer, ver=2))
        assert v2_err["code"] == ipc_errors.VERSION_MISMATCH and v2_eof is None
        assert v2_err["data"] == {"reason": "protocol-version", "client": 2, "daemon": 1}

        pre_err, pre_eof = _exchange(sock_path, _rpc_msg(90, "daemon.status", {}))
        assert pre_err["code"] == ipc_errors.INVALID_ARGUMENT and pre_eof is None

        bearer2 = _pair_over_wire(app, sock_path, target_host, tag_base=30)
        held = []
        try:
            for idx in range(4):
                conn = _dial(sock_path, CLIENT_PUBLIC_A)
                write_frame(conn, _hello_msg(40 + idx, target_host, bearer2))
                assert read_frame(conn)["ok"] is True
                held.append(conn)
            with _dial(sock_path, CLIENT_PUBLIC_A) as fifth:
                write_frame(fifth, _hello_msg(49, target_host, bearer2))
                _assert_closed_without_frame(fifth)
        finally:
            for conn in held:
                conn.close()
    finally:
        server.close()


@pytest.mark.parametrize("available", [False, True])
def test_stream_request_handoff_owns_authenticated_stream_until_return(
    short_tmp: Path, monkeypatch: pytest.MonkeyPatch, available: bool,
) -> None:
    from mobe.core.edge.api.request_catalog import mobile

    app, server, path, host = _ready_server(short_tmp)
    calls = []

    def serve(app_arg, session, frame, *, stream, stop_event, registry, expected_target_host_resolver):
        calls.append((app_arg, session.binding_id, frame, stop_event, registry, expected_target_host_resolver))
        write_frame(stream, {"type": "test-handoff"})

    monkeypatch.setattr(mobile, "serve_stream_request", serve if available else None, raising=False)
    try:
        bearer = _pair_over_wire(app, path, host)
        frame = {"wire": WIRE_PROTOCOL, "type": "stream-request", "requestId": _req_id("s", 3)}
        with _dial(path) as conn:
            write_frame(conn, _hello_msg(2, host, bearer))
            hello = read_frame(conn)
            assert hello is not None and hello["ok"] is True
            write_frame(conn, frame)
            reply = read_frame(conn)
            assert reply is not None
            if available:
                assert reply == {"type": "test-handoff"}
                assert len(calls) == 1 and calls[0][1]
                assert calls[0] == (app, calls[0][1], frame, server._stop_event, None, None)
            else:
                assert reply["code"] == ipc_errors.INVALID_ARGUMENT
                assert not calls
            _assert_closed_without_frame(conn)
    finally:
        server.close()
    assert not server._binding_streams


def test_close_wakes_idle_worker_immediately_with_zero_thread_leaks(short_tmp: Path) -> None:
    owner_uid = bind_home_identity(short_tmp)
    app = _RpcCapableFakeApp(
        mobe_home=short_tmp,
        forwarding_supervisor=FakeForwardingSupervisor(
            server_public=VECTOR_SERVER_PUBLIC, address=VECTOR_ADDRESS
        ),
    )
    sock_path = mobile_ingress_socket_path(short_tmp)
    target_host = derive_target_host(owner_uid, VECTOR_SERVER_PUBLIC)
    server = MobileAdmissionServer(app, socket_path=sock_path, handshake_timeout=2.0, idle_timeout=10.0)
    assert server.start() is True
    sock_path = server.socket_path
    conn = None
    try:
        bearer = _pair_over_wire(app, sock_path, target_host, tag_base=70)
        conn = _dial(sock_path, CLIENT_PUBLIC_A)
        write_frame(conn, _hello_msg(72, target_host, bearer))
        hello_ok = read_frame(conn)
        assert hello_ok is not None and hello_ok["ok"] is True

        time.sleep(0.05)
        started = time.monotonic()
        server.close()
        elapsed = time.monotonic() - started

        assert elapsed < 1.0
        leftover = [t.name for t in threading.enumerate() if t.name.startswith("mobile-admission")]
        assert leftover == []
    finally:
        if conn is not None:
            conn.close()
        server.close()


def test_handshake_total_deadline_stops_slow_drip_peer(short_tmp: Path) -> None:
    bind_home_identity(short_tmp)
    app = _RpcCapableFakeApp(
        mobe_home=short_tmp,
        forwarding_supervisor=FakeForwardingSupervisor(
            server_public=VECTOR_SERVER_PUBLIC, address=VECTOR_ADDRESS
        ),
    )
    sock_path = mobile_ingress_socket_path(short_tmp)
    server = MobileAdmissionServer(app, socket_path=sock_path, handshake_timeout=0.4, idle_timeout=5.0)
    assert server.start() is True
    sock_path = server.socket_path
    try:
        with _dial(sock_path, CLIENT_PUBLIC_A) as conn:
            started = time.monotonic()
            conn.sendall((100).to_bytes(4, "big") + b"{")
            conn.settimeout(0.15)
            closed = False
            while time.monotonic() - started < 1.2:
                try:
                    data = conn.recv(1)
                    if data == b"":
                        closed = True
                        break
                except TimeoutError:
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        closed = True
                        break
                except OSError:
                    closed = True
                    break
            elapsed = time.monotonic() - started
            assert closed is True
            assert elapsed < 1.0

        wait_until = time.monotonic() + 0.5
        while time.monotonic() < wait_until:
            with server._lock:
                if not server._workers and not server._streams:
                    break
            time.sleep(0.02)
        with server._lock:
            assert len(server._workers) == 0
            assert len(server._streams) == 0
    finally:
        server.close()


def test_daemon_application_starts_and_closes_mobile_admission_cleanly(
    short_tmp: Path, monkeypatch: Any
) -> None:
    home, state_dir = short_tmp / "home", short_tmp / "home" / "state"
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(short_tmp / "harness-state"))
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)

    bind_home_identity(home, owner=TEST_OWNER, user_id=TEST_USER_ID, issuer=TEST_ISSUER)
    app = DaemonApplication(
        state_dir=state_dir, socket_path=short_tmp / "d.sock",
        node_id="node-mobile-wire", mobe_home=home, **daemon_dependencies(),
    )
    before_threads = {t.name for t in threading.enumerate() if t.name.startswith("mobile-admission")}
    try:
        app._start_mobile_admission()
        sock_path = app._mobile_admission_server.socket_path
        assert sock_path.exists()
    finally:
        app._close()
    assert not sock_path.exists()
    after_threads = {t.name for t in threading.enumerate() if t.name.startswith("mobile-admission")}
    assert after_threads == before_threads


def test_unbounded_backend_can_listen_and_publishes_only_its_live_target(short_tmp: Path) -> None:
    from mobe.kernel.impl.manysys.ipc import active_local_ipc_backend, local_ipc_backend

    inner = active_local_ipc_backend()
    backend = SimpleNamespace(listen_supported=lambda: True, path_limit=lambda: None, listen=inner.listen)
    app = SimpleNamespace(mobe_home=short_tmp)
    server = MobileAdmissionServer(app)
    app._mobile_admission_server = server
    with local_ipc_backend(backend):
        try:
            assert server.start()
            target = DaemonApplication.mobile_ingress_target(app)
            assert target is not None and target.startswith("local:") and len(target) == 38
            actual = server.socket_path
            assert actual.exists()
            if os.name == "posix":
                assert actual.parent.name.endswith(target[6:])
                assert stat.S_IMODE(actual.stat().st_mode) == 0o600
            assert server.start() and server.forwarding_target == target
        finally:
            server.close()
        assert DaemonApplication.mobile_ingress_target(app) is None
        assert not actual.exists()
        if os.name == "posix":
            assert not actual.parent.exists()
        try:
            assert server.start() and server.forwarding_target != target
        finally:
            server.close()


def test_mobile_fatal_accept_withdraws_endpoint_and_allows_restart(short_tmp: Path) -> None:
    import errno
    from mobe.kernel.impl.manysys.ipc import local_ipc_backend

    closed = threading.Event()

    def accept():
        raise OSError(errno.EBADF, "listener lost")

    listener = SimpleNamespace(
        accept=accept, close=closed.set, settimeout=lambda _: None, forwarding_target="local:" + "0" * 32,
    )
    backend = SimpleNamespace(listen_supported=lambda: True, listen=lambda *args, **kw: listener)
    server = MobileAdmissionServer(SimpleNamespace(mobe_home=short_tmp))
    try:
        with local_ipc_backend(backend):
            assert server.start()
            assert closed.wait(2.0)
            assert server.forwarding_target is None
        assert server.start()
        assert server.forwarding_target not in (None, listener.forwarding_target)
    finally:
        server.close()


def test_unsupported_listener_does_not_bind_even_with_path_budget(short_tmp: Path) -> None:
    from mobe.kernel.impl.manysys.ipc import local_ipc_backend

    backend = SimpleNamespace(listen_supported=lambda: False, path_limit=lambda: 100)
    server = MobileAdmissionServer(SimpleNamespace(mobe_home=short_tmp))
    with local_ipc_backend(backend):
        assert not server.start()
    assert not server.socket_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode and symlink checks apply on POSIX")
def test_mobile_admission_rejects_unsafe_parent_and_preserves_foreign_file(short_tmp: Path) -> None:
    bad_home = short_tmp / "bad-mode-home"
    bad_dir = mobile_ingress_socket_path(bad_home).parent
    bad_dir.mkdir(parents=True, mode=0o755)
    os.chmod(bad_dir, 0o755)
    bad_server = MobileAdmissionServer(SimpleNamespace(mobe_home=bad_home))
    with pytest.raises(OSError, match="unsafe mobile ingress endpoint"):
        bad_server.start()
    assert bad_server.forwarding_target is None

    link_home = short_tmp / "link-home"
    real_target = short_tmp / "real-target"
    real_target.mkdir(mode=0o700)
    link_dir = mobile_ingress_socket_path(link_home).parent
    link_dir.parent.mkdir(parents=True, mode=0o700)
    link_dir.symlink_to(real_target)
    link_server = MobileAdmissionServer(SimpleNamespace(mobe_home=link_home))
    with pytest.raises(OSError, match="unsafe mobile ingress endpoint"):
        link_server.start()
    assert link_server.forwarding_target is None

    sentinel_home = short_tmp / "sentinel-home"
    sentinel_path = mobile_ingress_socket_path(sentinel_home)
    sentinel_path.parent.mkdir(parents=True, mode=0o700)
    os.chmod(sentinel_path.parent, 0o700)
    sentinel_path.write_text("do-not-unlink", encoding="utf-8")
    sentinel_server = MobileAdmissionServer(SimpleNamespace(mobe_home=sentinel_home))
    try:
        assert sentinel_server.start() is True
        assert sentinel_path.read_text(encoding="utf-8") == "do-not-unlink"
    finally:
        sentinel_server.close()
    assert sentinel_path.read_text(encoding="utf-8") == "do-not-unlink"


def test_two_homes_coexist_with_distinct_targets_and_isolated_cleanup(short_tmp: Path) -> None:
    home_a = short_tmp / "home-a"
    home_b = short_tmp / "home-b"
    server_a = MobileAdmissionServer(SimpleNamespace(mobe_home=home_a))
    server_b = MobileAdmissionServer(SimpleNamespace(mobe_home=home_b))
    try:
        assert server_a.start() is True
        assert server_b.start() is True
        target_a = server_a.forwarding_target
        target_b = server_b.forwarding_target
        path_a = server_a.socket_path
        path_b = server_b.socket_path
        assert target_a is not None and target_b is not None and target_a != target_b
        assert path_a != path_b and path_a.exists() and path_b.exists()
        server_a.close()
        assert server_a.forwarding_target is None
        assert not path_a.exists()
        assert server_b.forwarding_target == target_b
        assert path_b.exists()
        with connect_local_ipc(path_b, timeout=2.0) as conn:
            assert conn is not None
    finally:
        server_a.close()
        server_b.close()
    assert not path_b.exists()


def test_reject_pair_over_wire_preserves_the_receipt_until_expiry(short_tmp: Path) -> None:
    clock = FakeClock()
    host = derive_target_host(bind_home_identity(short_tmp), VECTOR_SERVER_PUBLIC)
    supervisor = FakeForwardingSupervisor(server_public=VECTOR_SERVER_PUBLIC, address=VECTOR_ADDRESS)
    app = FakeDaemonApp(mobe_home=short_tmp, forwarding_supervisor=supervisor, clock_ms=clock)
    server = MobileAdmissionServer(app, socket_path=mobile_ingress_socket_path(short_tmp))
    assert server.start()
    try:
        created = METHOD_REGISTRY.invoke(app, "mobile.pair.create", {"port": 7555})
        secret = parse_pairing_code(created["pairingCode"]).secret
        assert _exchange(server.socket_path, _pair_msg(1, host, secret))[0]["status"] == "pending"
        params = {"clientPublic": CLIENT_PUBLIC_A, "pairingId": created["pairingId"]}
        METHOD_REGISTRY.invoke(app, "mobile.pair.reject", params)
        refused, eof = _exchange(server.socket_path, _status_msg(2, host, secret))
        assert refused["code"] == ipc_errors.PREVIEW_EXPIRED and eof is None
        assert refused["data"] == {"reason": "pairing-rejected"} and "bearer" not in refused
        assert supervisor.mobile_exposed_port == 7555
        clock.advance_ms(created["expiresAtMs"] - clock())
        deadline = time.monotonic() + 5
        while supervisor.mobile_exposed_port is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert supervisor.mobile_unexpose_calls == [7555]
        assert app.mobile_access_store().exposed_port() is None
    finally:
        server.close()
