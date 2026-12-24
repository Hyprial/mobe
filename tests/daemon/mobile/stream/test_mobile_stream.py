"""TDD tests for mobile stream capability negotiation, SSE admission, revalidation, and cancellation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import io
import json
from pathlib import Path
import socket
import threading
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog.mobile.admission import (
    CAPABILITY_SERVER_STREAM,
    FORBIDDEN_IDENTITY_FIELDS,
    LEGACY_MOBILE_STREAM_WHITELIST,
    LEGACY_MOBILE_WHITELIST,
    build_mobile_catalog,
    handle_hello,
    handle_rpc_request,
    serve_stream_request,
)
from mobe.core.edge.api.request_catalog.mobile.codec import derive_target_host
from mobe.core.edge.api.request_catalog.mobile.wire import (
    INTERFACE_VERSION,
    WIRE_PROTOCOL,
    compute_catalog_digest,
    compute_method_revision,
    read_frame,
)
from mobe.kernel import DaemonRequestError, LocalIpcStream, canonical_user_uri, ipc_errors

from ..support import (
    CLIENT_PUBLIC_A,
    FakeDaemonApp,
    FakeForwardingSupervisor,
    TEST_OWNER,
    VECTOR_SERVER_PUBLIC,
    bind_home_identity,
)

HELLO_ID = "h_" + ("A" * 22)
RPC_ID = "r_" + ("B" * 22)
DOC_ID = "c." + ("a" * 26)
OTHER_DOC_ID = "c." + ("b" * 26)


class _BufferStream:
    def __init__(self, initial: bytes = b"") -> None:
        self._reader = io.BytesIO(initial)
        self.written = bytearray()
        self.timeouts: list[float | None] = []

    def recv(self, size: int) -> bytes:
        return self._reader.read(size)

    def sendall(self, data: bytes) -> None:
        self.written.extend(data)

    def settimeout(self, timeout: float | None) -> None:
        self.timeouts.append(timeout)


class _FakeSubscription:
    def __init__(
        self,
        items: list[dict[str, Any] | None | Exception],
        *,
        on_exit: Callable[[], None] | None = None,
        wait_for_cancel: threading.Event | None = None,
    ) -> None:
        self._items = list(items)
        self._on_exit = on_exit
        self._wait_for_cancel = wait_for_cancel
        self.waiting_for_cancel = threading.Event()
        self.cancel_observed = False
        self.exited = False

    def next_frame(self, cancelled: Callable[[], bool]) -> dict[str, Any] | None:
        if self._items:
            item = self._items.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        if self._wait_for_cancel is not None:
            self.waiting_for_cancel.set()
            while not self._wait_for_cancel.is_set():
                if cancelled():
                    self.cancel_observed = True
                    return None
                self._wait_for_cancel.wait(0.01)
        return None


def _pair(app: FakeDaemonApp, owner_uid: str, target_host: str) -> str:
    store = app.mobile_access_store()
    created = store.create(owner_uid=owner_uid, target_host=target_host)
    store.handle_pair_request(
        target_host=target_host,
        secret=created.secret,
        client_public=CLIENT_PUBLIC_A,
        installation_name="Test Phone",
        tunnel_public=CLIENT_PUBLIC_A,
        expected_target_host=target_host,
    )
    store.confirm(owner_uid=owner_uid, client_public=CLIENT_PUBLIC_A)
    issued = store.handle_pair_status(
        target_host=target_host,
        secret=created.secret,
        client_public=CLIENT_PUBLIC_A,
        tunnel_public=CLIENT_PUBLIC_A,
        expected_target_host=target_host,
    )
    assert issued.bearer is not None
    return issued.bearer


def _paired_app(tmp_path: Path) -> tuple[FakeDaemonApp, str, str, str]:
    owner_uid = bind_home_identity(tmp_path)
    app = FakeDaemonApp(
        mobe_home=tmp_path,
        forwarding_supervisor=FakeForwardingSupervisor(server_public=VECTOR_SERVER_PUBLIC),
    )
    app.inbox_service_ready = True
    target_host = derive_target_host(owner_uid, VECTOR_SERVER_PUBLIC)
    return app, owner_uid, target_host, _pair(app, owner_uid, target_host)


def _hello(target_host: str, bearer: str, *, capabilities: Any = ...) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "wire": WIRE_PROTOCOL,
        "type": "hello",
        "requestId": HELLO_ID,
        "interfaceVersion": INTERFACE_VERSION,
        "targetHost": target_host,
        "bearer": bearer,
    }
    if capabilities is not ...:
        frame["capabilities"] = capabilities
    return frame


def _stream_req(method: str, params: dict[str, Any], *, rev: str | None = None) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "wire": WIRE_PROTOCOL,
        "type": "stream-request",
        "requestId": RPC_ID,
        "method": method,
        "params": params,
    }
    if rev is not None:
        frame["revision"] = rev
    return frame


def _decode_first_frame_and_tail(raw: bytes) -> tuple[dict[str, Any], bytes]:
    length = int.from_bytes(raw[:4], "big")
    head = json.loads(raw[4 : 4 + length].decode("utf-8"))
    return head, raw[4 + length :]


def _open_event(seq: int = 1, reason: str = "open") -> dict[str, Any]:
    return {"type": "reset", "seq": seq, "epoch": "ep-1", "phase": "serving", "reason": reason}


def test_capability_negotiation_preserves_legacy_catalog_and_adds_stream_mode(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)

    legacy_digest, legacy_methods = build_mobile_catalog(app)
    assert tuple(entry["name"] for entry in legacy_methods) == LEGACY_MOBILE_WHITELIST
    assert all("mode" not in entry for entry in legacy_methods)

    legacy_session, legacy_ok = handle_hello(app, _hello(target_host, bearer), peer_public=CLIENT_PUBLIC_A)
    assert legacy_session is not None
    assert "capabilities" not in legacy_ok
    assert legacy_ok["catalogDigest"] == legacy_digest
    assert tuple(entry["name"] for entry in legacy_ok["methods"]) == LEGACY_MOBILE_WHITELIST

    stream_session, stream_ok = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM, "unknown-future"]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert stream_session is not None
    assert stream_ok["capabilities"] == [CAPABILITY_SERVER_STREAM]
    names = tuple(entry["name"] for entry in stream_ok["methods"])
    assert names == tuple(sorted((*LEGACY_MOBILE_WHITELIST, *LEGACY_MOBILE_STREAM_WHITELIST)))
    sub_entry = next(entry for entry in stream_ok["methods"] if entry["name"] == "daemon.subscribe")
    assert sub_entry["mode"] == "server-stream"
    assert sub_entry["mutates"] is False
    assert sub_entry["state"] == "not-ready"
    assert sub_entry["callable"] is False
    assert FORBIDDEN_IDENTITY_FIELDS.isdisjoint(sub_entry["paramsSchema"].get("properties", {}))
    assert sub_entry["revision"] == compute_method_revision(
        "daemon.subscribe",
        False,
        sub_entry["paramsSchema"],
        sub_entry["resultSchema"],
        mode="server-stream",
    )
    assert sub_entry["revision"] != compute_method_revision(
        "daemon.subscribe",
        False,
        sub_entry["paramsSchema"],
        sub_entry["resultSchema"],
    )
    assert stream_ok["catalogDigest"] == compute_catalog_digest(stream_ok["methods"])
    assert stream_ok["catalogDigest"] != legacy_digest

    @contextmanager
    def _ready_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        yield _FakeSubscription([{"result": _open_event()}])

    app.open_subscription = _ready_open
    _ready_session, ready_ok = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    ready_sub = next(entry for entry in ready_ok["methods"] if entry["name"] == "daemon.subscribe")
    assert ready_sub["state"] == "available" and ready_sub["callable"] is True
    assert ready_ok["catalogDigest"] == stream_ok["catalogDigest"]

    for bad_caps in ("server-stream", [123], [""], [CAPABILITY_SERVER_STREAM, CAPABILITY_SERVER_STREAM]):
        bad_session, bad_reply = handle_hello(
            app,
            _hello(target_host, bearer, capabilities=bad_caps),
            peer_public=CLIENT_PUBLIC_A,
        )
        assert bad_session is None
        assert bad_reply["code"] == ipc_errors.INVALID_ARGUMENT


def test_unary_and_stream_dispatch_remain_strictly_isolated(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)

    legacy_session, _ = handle_hello(app, _hello(target_host, bearer), peer_public=CLIENT_PUBLIC_A)
    stream_session, _ = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert legacy_session is not None and stream_session is not None

    unary_req = {
        "wire": WIRE_PROTOCOL,
        "type": "request",
        "requestId": RPC_ID,
        "method": "daemon.subscribe",
        "params": {},
    }
    resp_legacy, close_legacy = handle_rpc_request(app, legacy_session, unary_req)
    assert not close_legacy and resp_legacy["code"] == ipc_errors.METHOD_NOT_FOUND
    resp_stream, close_stream = handle_rpc_request(app, stream_session, unary_req)
    assert not close_stream and resp_stream["code"] == ipc_errors.INVALID_ARGUMENT

    buf_legacy = _BufferStream()
    opened_legacy = serve_stream_request(app, legacy_session, _stream_req("daemon.subscribe", {}), stream=buf_legacy)
    assert opened_legacy is False
    err_legacy = read_frame(_BufferStream(bytes(buf_legacy.written)))
    assert err_legacy is not None and err_legacy["ok"] is False and err_legacy["code"] == ipc_errors.METHOD_NOT_FOUND

    stale = _BufferStream()
    request = _stream_req("daemon.subscribe", {}, rev="stale")
    assert not serve_stream_request(app, stream_session, request, stream=stale)
    mismatch = read_frame(_BufferStream(bytes(stale.written)))
    assert mismatch and mismatch["code"] == ipc_errors.VERSION_MISMATCH

    buf_unary = _BufferStream()
    opened_unary = serve_stream_request(app, stream_session, _stream_req("daemon.status", {}), stream=buf_unary)
    assert opened_unary is False
    err_unary = read_frame(_BufferStream(bytes(buf_unary.written)))
    assert err_unary is not None and err_unary["ok"] is False and err_unary["code"] == ipc_errors.INVALID_ARGUMENT

    for field in ("from", "actor", "owner"):
        buf_forbid = _BufferStream()
        opened = serve_stream_request(
            app,
            stream_session,
            _stream_req("daemon.subscribe", {field: "user:spoof"}),
            stream=buf_forbid,
        )
        assert opened is False
        err = read_frame(_BufferStream(bytes(buf_forbid.written)))
        assert err is not None and err["code"] == ipc_errors.INVALID_ARGUMENT and err["data"] == {"field": field}


def test_stream_open_verifies_first_frame_injects_owner_and_emits_raw_sse(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)
    seen_calls: list[dict[str, Any]] = []
    exited = False

    def _mark_exit() -> None:
        nonlocal exited
        exited = True

    @contextmanager
    def _open_subscription(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        seen_calls.append(dict(params))
        assert authorize() is True
        sub = _FakeSubscription(
            [
                {"result": _open_event(1, "open")},
                {"heartbeat": True},
                {
                    "result": {
                        "type": "history",
                        "seq": 2,
                        "epoch": "ep-1",
                        "phase": "serving",
                        "conversationId": DOC_ID,
                        "version": "v2",
                    }
                },
                {"result": {"type": "catalog", "seq": 3, "epoch": "ep-1", "phase": "reconciled"}},
                {
                    "result": {
                        "type": "history",
                        "seq": 4,
                        "epoch": "ep-1",
                        "phase": "reconciled",
                        "conversationId": DOC_ID,
                        "version": "v3",
                    }
                },
            ],
            on_exit=_mark_exit,
        )
        try:
            yield sub
        finally:
            sub.exited = True
            _mark_exit()

    app.open_subscription = _open_subscription
    session, _ = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None

    buf = _BufferStream()
    opened = serve_stream_request(
        app,
        session,
        _stream_req("daemon.subscribe", {"conversationId": DOC_ID}),
        stream=buf,
    )
    assert opened is True
    assert exited is True
    assert seen_calls == [{"from": canonical_user_uri(TEST_OWNER), "conversationId": DOC_ID}]

    head, sse_bytes = _decode_first_frame_and_tail(bytes(buf.written))
    assert head == {
        "wire": WIRE_PROTOCOL,
        "type": "stream-open",
        "requestId": RPC_ID,
        "ok": True,
        "method": "daemon.subscribe",
        "dispatch": "dispatched",
        "mediaType": "text/event-stream",
    }
    sse_text = sse_bytes.decode("utf-8")
    blocks = [block for block in sse_text.split("\n\n") if block]
    assert len(blocks) == 4
    assert blocks[0].startswith("event: reset\ndata: ")
    assert json.loads(blocks[0].split("data: ", 1)[1]) == _open_event(1, "open")
    assert blocks[1] == ": ping"
    assert blocks[2].startswith("event: history\ndata: ")
    assert json.loads(blocks[2].split("data: ", 1)[1])["version"] == "v2"
    assert blocks[3].startswith("event: catalog\ndata: ")
    assert json.loads(blocks[3].split("data: ", 1)[1])["seq"] == 3


def test_pre_open_errors_and_bad_first_frame_return_error_envelope_only(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)

    @contextmanager
    def _refuse_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_FOUND, "missing conversation")
        yield

    app.open_subscription = _refuse_open
    session, _ = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None

    buf_err = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {"conversationId": DOC_ID}), stream=buf_err) is False
    err_frame, tail = _decode_first_frame_and_tail(bytes(buf_err.written))
    assert err_frame["ok"] is False and err_frame["code"] == ipc_errors.CONVERSATION_NOT_FOUND
    assert err_frame["dispatch"] == "dispatched" and tail == b""

    @contextmanager
    def _bad_first(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        yield _FakeSubscription([{"result": {"type": "catalog", "seq": 1, "epoch": "ep-1", "phase": "serving"}}])

    app.open_subscription = _bad_first
    buf_bad = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {}), stream=buf_bad) is False
    bad_frame, bad_tail = _decode_first_frame_and_tail(bytes(buf_bad.written))
    assert bad_frame["ok"] is False and bad_frame["code"] == "INVALID_RESPONSE" and bad_tail == b""

    @contextmanager
    def _bad_second(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        yield _FakeSubscription(
            [
                {"result": _open_event(1, "open")},
                {
                    "result": {
                        "type": "history",
                        "seq": 2,
                        "epoch": "ep-1",
                        "phase": "serving",
                        "conversationId": OTHER_DOC_ID,
                        "version": "v2",
                    }
                },
            ]
        )

    app.open_subscription = _bad_second
    buf_mid = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {"conversationId": DOC_ID}), stream=buf_mid) is True
    mid_head, mid_tail = _decode_first_frame_and_tail(bytes(buf_mid.written))
    assert mid_head["type"] == "stream-open"
    assert OTHER_DOC_ID not in mid_tail.decode("utf-8")
    assert '"ok":false' not in mid_tail.decode("utf-8")


def test_revocation_and_socket_cancel_stop_stream_immediately(tmp_path: Path) -> None:
    app, owner_uid, target_host, bearer = _paired_app(tmp_path)
    gate = threading.Event()
    auth_checks: list[bool] = []

    @contextmanager
    def _revoke_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        auth_checks.append(authorize())
        class _RevokeSub:
            def __init__(self) -> None:
                self._step = 0

            def next_frame(self, cancelled: Callable[[], bool]) -> dict[str, Any] | None:
                self._step += 1
                if self._step == 1:
                    return {"result": _open_event(1, "open")}
                app.mobile_access_store().revoke(owner_uid=owner_uid, client_public=CLIENT_PUBLIC_A)
                auth_checks.append(authorize())
                return {
                    "result": {
                        "type": "history",
                        "seq": 2,
                        "epoch": "ep-1",
                        "phase": "serving",
                        "conversationId": DOC_ID,
                        "version": "should-not-send",
                    }
                }

        yield _RevokeSub()

    app.open_subscription = _revoke_open
    session, _ = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None
    buf_rev = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {"conversationId": DOC_ID}), stream=buf_rev) is True
    assert auth_checks == [True, False]
    _head, rev_tail = _decode_first_frame_and_tail(bytes(buf_rev.written))
    assert "should-not-send" not in rev_tail.decode("utf-8")

    bearer2 = _pair(app, owner_uid, target_host)
    observed_sub: list[_FakeSubscription] = []

    @contextmanager
    def _blocking_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        sub = _FakeSubscription([{"result": _open_event(1, "open")}], wait_for_cancel=gate)
        observed_sub.append(sub)
        yield sub

    app.open_subscription = _blocking_open
    session2, _ = handle_hello(
        app,
        _hello(target_host, bearer2, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session2 is not None

    for action in ("close", "unexpected-command"):
        server_sock, client_sock = socket.socketpair()
        server_sock.settimeout(2.0)
        client_sock.settimeout(2.0)
        worker = threading.Thread(
            target=serve_stream_request,
            args=(app, session2, _stream_req("daemon.subscribe", {})),
            kwargs={"stream": LocalIpcStream(server_sock) if action == "close" else server_sock},
            daemon=True,
        )
        worker.start()
        try:
            open_frame = read_frame(client_sock)
            assert open_frame is not None and open_frame["type"] == "stream-open"
            first_chunk = client_sock.recv(4096)
            assert b"event: reset\n" in first_chunk
            assert observed_sub[-1].waiting_for_cancel.wait(timeout=2.0)
            if action == "close":
                client_sock.close()
            else:
                client_sock.sendall(b"unexpected-bytes")
            worker.join(timeout=2.0)
            assert not worker.is_alive()
            assert observed_sub[-1].cancel_observed is True
        finally:
            gate.set()
            try:
                server_sock.close()
            except OSError:
                pass
            try:
                client_sock.close()
            except OSError:
                pass
            gate.clear()


def test_stream_rejects_unready_oversized_and_stops_on_expiry_or_owner_change(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)
    session, _ = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None

    buf_unready = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {}), stream=buf_unready) is False
    unready_frame, tail = _decode_first_frame_and_tail(bytes(buf_unready.written))
    assert unready_frame["code"] == ipc_errors.DAEMON_NOT_READY and tail == b""

    @contextmanager
    def _oversized_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        yield _FakeSubscription([{"result": {**_open_event(1, "open"), "epoch": "e" * 5000}}])

    app.open_subscription = _oversized_open
    buf_big = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {}), stream=buf_big) is False
    big_frame, big_tail = _decode_first_frame_and_tail(bytes(buf_big.written))
    assert big_frame["code"] == "INVALID_RESPONSE" and big_tail == b""

    @contextmanager
    def _expiry_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        yield _FakeSubscription(
            [
                {"result": _open_event(1, "open")},
                {"result": _open_event(2, "expiry")},
                {"result": {"type": "catalog", "seq": 3, "epoch": "ep-1", "phase": "serving"}},
            ]
        )

    app.open_subscription = _expiry_open
    buf_exp = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {}), stream=buf_exp) is True
    _exp_head, exp_tail = _decode_first_frame_and_tail(bytes(buf_exp.written))
    exp_blocks = [block for block in exp_tail.decode("utf-8").split("\n\n") if block]
    assert len(exp_blocks) == 2
    assert '"reason":"expiry"' in exp_blocks[1]

    @contextmanager
    def _owner_drop_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[Any]:
        class _DropSub:
            def __init__(self) -> None:
                self._step = 0

            def next_frame(self, cancelled: Callable[[], bool]) -> dict[str, Any] | None:
                self._step += 1
                if self._step == 1:
                    return {"result": _open_event(1, "open")}
                app.owner = None
                return {"result": {"type": "catalog", "seq": 2, "epoch": "ep-1", "phase": "serving"}}

        yield _DropSub()

    app.open_subscription = _owner_drop_open
    buf_owner = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {}), stream=buf_owner) is True
    _owner_head, owner_tail = _decode_first_frame_and_tail(bytes(buf_owner.written))
    assert '"type":"catalog"' not in owner_tail.decode("utf-8")


def test_mobile_stream_quota_real_time_peer_check_and_unblocked_unary_writes(tmp_path: Path) -> None:
    app, owner_uid, target_host, bearer = _paired_app(tmp_path)
    app.handle = lambda _m, _p: {"running": True, "version": "0.5.5.5", "phase": "reconciled"}
    entered = threading.Event()
    release = threading.Event()

    @contextmanager
    def _held_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        entered.set()
        yield _FakeSubscription([{"result": _open_event(1, "open")}], wait_for_cancel=release)

    app.open_subscription = _held_open
    session, _ = handle_hello(
        app,
        _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None

    server_sock, client_sock = socket.socketpair()
    server_sock.settimeout(2.0)
    client_sock.settimeout(2.0)
    worker = threading.Thread(
        target=serve_stream_request,
        args=(app, session, _stream_req("daemon.subscribe", {})),
        kwargs={"stream": server_sock},
        daemon=True,
    )
    worker.start()
    try:
        assert entered.wait(timeout=2.0)
        head = read_frame(client_sock)
        assert head is not None and head["type"] == "stream-open"
        assert b"event: reset\n" in client_sock.recv(4096)

        buf_second = _BufferStream()
        opened_second = serve_stream_request(
            app,
            session,
            _stream_req("daemon.subscribe", {}),
            stream=buf_second,
        )
        assert opened_second is False
        second_err = read_frame(_BufferStream(bytes(buf_second.written)))
        assert second_err is not None and second_err["ok"] is False
        assert second_err["code"] == ipc_errors.DAEMON_UNAVAILABLE
        assert second_err["dispatch"] == "not-dispatched"

        unary_resp, unary_close = handle_rpc_request(
            app,
            session,
            {
                "wire": WIRE_PROTOCOL,
                "type": "request",
                "requestId": RPC_ID,
                "method": "daemon.status",
                "params": {},
            },
        )
        assert not unary_close and unary_resp["ok"] is True

        app.forwarding_supervisor = FakeForwardingSupervisor(server_public="nodekey:" + ("9" * 64))
        worker.join(timeout=2.0)
        assert not worker.is_alive()
    finally:
        release.set()
        try:
            server_sock.close()
        except OSError:
            pass
        try:
            client_sock.close()
        except OSError:
            pass

    app.forwarding_supervisor = FakeForwardingSupervisor(server_public=VECTOR_SERVER_PUBLIC)

    @contextmanager
    def _quick_open(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[_FakeSubscription]:
        yield _FakeSubscription([{"result": _open_event(1, "open")}])

    app.open_subscription = _quick_open
    buf_after = _BufferStream()
    assert serve_stream_request(app, session, _stream_req("daemon.subscribe", {}), stream=buf_after) is True

    buf_cap = _BufferStream()
    assert (
        serve_stream_request(
            app,
            session,
            _stream_req("daemon.subscribe", {}),
            stream=buf_cap,
            max_total_streams=0,
        )
        is False
    )
    cap_err = read_frame(_BufferStream(bytes(buf_cap.written)))
    assert cap_err is not None and cap_err["code"] == ipc_errors.DAEMON_UNAVAILABLE


@pytest.mark.parametrize("hint", ["agents", "groups"])
def test_mobile_stream_never_receives_hint_frames_even_when_it_asks(tmp_path: Path, hint: str) -> None:
    from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub

    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)
    hub = SubscriptionHub()
    seen: list[tuple[dict[str, Any], dict[str, Any]]] = []
    first = threading.Event()

    @contextmanager
    def _open_subscription(params: dict[str, Any], **transport: Any) -> Iterator[Any]:
        seen.append((dict(params), dict(transport)))
        asked = transport.get("agent_list", False) and params.get(hint) is True
        with hub.open(document=params.get("conversationId"), root=None, state=lambda: ("ep-1", "serving"),
                      authorize=transport["authorize"], **{hint: asked}) as subscription:
            original = subscription.next_frame

            def next_frame(cancelled: Callable[[], bool]) -> dict[str, Any] | None:
                frame = original(cancelled)
                first.set()
                return frame

            subscription.next_frame = next_frame
            yield subscription

    app.open_subscription = _open_subscription
    session, _ = handle_hello(app, _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM]),
                              peer_public=CLIENT_PUBLIC_A)
    assert session is not None
    buf = _BufferStream()
    request = _stream_req("daemon.subscribe", {"conversationId": DOC_ID, hint: True})
    worker = threading.Thread(target=serve_stream_request, args=(app, session, request), kwargs={"stream": buf})
    worker.start()
    assert first.wait(5)
    for _ in range(3):
        getattr(hub, f"{hint}_changed")()
    hub.history(DOC_ID)
    for _ in range(250):
        if b"event: history" in bytes(buf.written) or not worker.is_alive():
            break
        threading.Event().wait(0.02)
    hub.seal()
    worker.join(5)
    assert not worker.is_alive()
    assert [set(transport) for _params, transport in seen] == [{"authorize"}]
    _head, sse = _decode_first_frame_and_tail(bytes(buf.written))
    events = [json.loads(block.split("data: ", 1)[1]) for block in sse.decode().split("\n\n") if "data: " in block]
    assert [(event["type"], event["seq"]) for event in events] == [("reset", 1), ("history", 2)]
