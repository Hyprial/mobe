"""Unit tests for mobile wire framing, revision/catalog digests, and admission dispatch."""

from __future__ import annotations

import io
import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.edge.api.request_catalog.mobile.admission import (
    FORBIDDEN_IDENTITY_FIELDS,
    LEGACY_MOBILE_WHITELIST,
    LEGACY_VERIFIED_WRITES,
    build_mobile_catalog,
    handle_hello,
    handle_rpc_request,
    project_mobile_params_schema,
)
from mobe.core.edge.api.request_catalog.mobile.codec import canonical_json_bytes, derive_target_host
from mobe.core.edge.api.request_catalog.mobile.wire import (
    INTERFACE_VERSION,
    MAX_FRAME_BYTES,
    MAX_REQUEST_PARAMS_BYTES,
    WIRE_PROTOCOL,
    FrameProtocolError,
    compute_catalog_digest,
    compute_method_revision,
    encode_frame,
    error_frame,
    read_frame,
    write_frame,
)
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors

from tests.daemon.conversations.group_requests.group_request_support import group_daemon
from tests.support.golden.app import golden_daemon as golden_daemon

from .support import (
    CLIENT_PUBLIC_A,
    CLIENT_PUBLIC_B,
    FakeDaemonApp,
    FakeForwardingSupervisor,
    TEST_OWNER,
    VECTOR_SERVER_PUBLIC,
    bind_home_identity,
)

HELLO_ID = "h_" + ("A" * 22)
RPC_ID = "r_" + ("B" * 22)
OP_KEY = "op_" + ("k" * 25)
GROUP_ID = "g." + ("a" * 26)
POST_PARAMS = {"conversationId": GROUP_ID, "message": "hello", "summary": "s", "idempotencyKey": OP_KEY}


class _BufferStream:
    def __init__(self, initial: bytes = b"", *, fail_after_reads: int | None = None) -> None:
        self._reader = io.BytesIO(initial)
        self.written = bytearray()
        self.read_calls = 0
        self._fail_after_reads = fail_after_reads

    def recv(self, size: int) -> bytes:
        self.read_calls += 1
        if self._fail_after_reads is not None and self.read_calls > self._fail_after_reads:
            raise AssertionError("stream recv called past oversized header")
        return self._reader.read(size)

    def sendall(self, data: bytes) -> None:
        self.written.extend(data)


def _rpc(
    method: str,
    params: dict[str, Any],
    *,
    rev: str | None = None,
    op_key: str | None = None,
) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "wire": WIRE_PROTOCOL, "type": "request", "requestId": RPC_ID, "method": method, "params": params,
    }
    if rev is not None:
        frame["revision"] = rev
    if op_key is not None:
        frame["operationKey"] = op_key
    return frame


def _paired_app(tmp_path: Path) -> tuple[FakeDaemonApp, str, str, str]:
    owner_uid = bind_home_identity(tmp_path)
    app = FakeDaemonApp(
        mobe_home=tmp_path,
        forwarding_supervisor=FakeForwardingSupervisor(server_public=VECTOR_SERVER_PUBLIC),
    )
    app.inbox_service_ready = True
    target_host = derive_target_host(owner_uid, VECTOR_SERVER_PUBLIC)
    return app, owner_uid, target_host, _pair(app, owner_uid, target_host)


def _pair(app: Any, owner_uid: str, target_host: str) -> str:
    store = app.mobile_access_store()
    created = store.create(owner_uid=owner_uid, target_host=target_host)
    store.handle_pair_request(
        target_host=target_host, secret=created.secret, client_public=CLIENT_PUBLIC_A,
        installation_name="Test Phone", tunnel_public=CLIENT_PUBLIC_A, expected_target_host=target_host,
    )
    store.confirm(owner_uid=owner_uid, client_public=CLIENT_PUBLIC_A)
    issued = store.handle_pair_status(
        target_host=target_host, secret=created.secret, client_public=CLIENT_PUBLIC_A,
        tunnel_public=CLIENT_PUBLIC_A, expected_target_host=target_host,
    )
    assert issued.bearer is not None
    return issued.bearer


def test_frame_codec_roundtrip_eof_and_protocol_rejections() -> None:
    stream = _BufferStream()
    payload = {"wire": WIRE_PROTOCOL, "type": "hello", "text": "你好"}
    write_frame(stream, payload)
    reader = _BufferStream(bytes(stream.written))
    assert read_frame(reader) == payload and read_frame(reader) is None

    with pytest.raises(FrameProtocolError):
        read_frame(_BufferStream((0).to_bytes(4, "big")))

    guarded = _BufferStream((MAX_FRAME_BYTES + 1).to_bytes(4, "big") + b"X" * 64, fail_after_reads=1)
    with pytest.raises(FrameProtocolError):
        read_frame(guarded)
    assert guarded.read_calls == 1

    for bad_raw in (
        b"\x00\x00",
        (10).to_bytes(4, "big") + b"short",
        (4).to_bytes(4, "big") + b"\xef\xbb\xbf{}",
        (2).to_bytes(4, "big") + b"\xff\xfe",
        (13).to_bytes(4, "big") + b'{"a":1,"a":2}',
        (10).to_bytes(4, "big") + b'{"x":NaN }',
        (2).to_bytes(4, "big") + b"[]",
        len(b'{"a":' * 50_000).to_bytes(4, "big") + (b'{"a":' * 50_000),
        len(b"[" * 100_000).to_bytes(4, "big") + (b"[" * 100_000),
    ):
        with pytest.raises(FrameProtocolError):
            read_frame(_BufferStream(bad_raw))

    with pytest.raises(FrameProtocolError):
        encode_frame({"blob": "x" * (MAX_FRAME_BYTES + 1)})


def test_spec_section_7_4_revision_vector_and_catalog_digest_stability(tmp_path: Path) -> None:
    params_schema = {"additionalProperties": False, "properties": {}, "type": "object"}
    result_schema = {
        "additionalProperties": False,
        "properties": {
            "phase": {"type": "string"},
            "running": {"const": True},
            "version": {"minLength": 1, "type": "string"},
        },
        "required": ["running", "version", "phase"],
        "type": "object",
    }
    doc = {"mutates": False, "name": "daemon.status", "paramsSchema": params_schema, "resultSchema": result_schema}
    assert len(canonical_json_bytes(doc)) == 329
    assert (
        compute_method_revision("daemon.status", False, params_schema, result_schema)
        == "sha256:0999d0a0c15673eafd360ffb0ce9395d1a34b019ba6acbe7766a9c309e8a0f6f"
    )

    app = FakeDaemonApp(mobe_home=tmp_path)
    app.inbox_service_ready = True
    digest_ready, methods_ready = build_mobile_catalog(app)
    assert tuple(e["name"] for e in methods_ready) == LEGACY_MOBILE_WHITELIST
    group_read = next(item for item in methods_ready if item["name"] == "conversations.get")
    assert not group_read["mutates"]
    assert set(group_read["paramsSchema"]["properties"]) == {"conversationId"}
    assert group_read["paramsSchema"]["required"] == ["conversationId"]
    assert list(LEGACY_VERIFIED_WRITES) == ["conversations.post", "message.send"]
    expected_keys = {"name", "callable", "state", "mutates", "revision", "paramsSchema", "resultSchema"}
    for entry in methods_ready:
        assert set(entry) == expected_keys and entry["state"] == "available" and entry["callable"] is True
        assert FORBIDDEN_IDENTITY_FIELDS.isdisjoint(entry["paramsSchema"].get("properties", {}))
        assert FORBIDDEN_IDENTITY_FIELDS.isdisjoint(entry["paramsSchema"].get("required", []))
        assert (
            compute_method_revision(entry["name"], entry["mutates"], entry["paramsSchema"], entry["resultSchema"])
            == entry["revision"]
        )

    assert "actor" not in project_mobile_params_schema(METHOD_REGISTRY.get("message.send").spec)["properties"]
    assert "actor" not in project_mobile_params_schema(METHOD_REGISTRY.get("message.send.key_lookup").spec)["properties"]

    app.inbox_service_ready = False
    digest_no_inbox, methods_no_inbox = build_mobile_catalog(app)
    assert digest_no_inbox == digest_ready and compute_catalog_digest(methods_no_inbox) == digest_ready
    by_name = {entry["name"]: entry for entry in methods_no_inbox}
    assert by_name["message.send"]["state"] == "not-ready" and by_name["message.send"]["callable"] is False
    assert by_name["daemon.status"]["state"] == "available" and by_name["daemon.status"]["callable"] is True


def test_hello_validation_and_error_matrix(tmp_path: Path) -> None:
    app, owner_uid, target_host, bearer = _paired_app(tmp_path)
    base_hello = {
        "wire": WIRE_PROTOCOL, "type": "hello", "requestId": HELLO_ID,
        "interfaceVersion": INTERFACE_VERSION, "targetHost": target_host, "bearer": bearer,
    }
    session, ok_frame = handle_hello(app, base_hello, peer_public=CLIENT_PUBLIC_A)
    assert session is not None and ok_frame["ok"] is True and ok_frame["ownerScope"] == owner_uid

    s_ver, r_ver = handle_hello(app, {**base_hello, "wire": "mobe-mobile/2", "interfaceVersion": 2}, peer_public=CLIENT_PUBLIC_A)
    assert s_ver is None and r_ver["code"] == ipc_errors.VERSION_MISMATCH
    assert r_ver["data"] == {"reason": "protocol-version", "client": 2, "daemon": 1}

    s_host, r_host = handle_hello(app, {**base_hello, "targetHost": "h." + ("a" * 26)}, peer_public=CLIENT_PUBLIC_A)
    assert s_host is None and r_host["code"] == ipc_errors.TARGET_NOT_FOUND and r_host["data"] == {"reason": "target-mismatch"}

    s_tun, r_tun = handle_hello(app, base_hello, peer_public=CLIENT_PUBLIC_B)
    assert s_tun is None and r_tun["code"] == ipc_errors.CALLER_NOT_AUTHORIZED and r_tun["data"] == {"reason": "tunnel-mismatch"}

    s_unk, r_unk = handle_hello(app, {**base_hello, "bearer": "Z" * 43}, peer_public=CLIENT_PUBLIC_A)
    assert s_unk is None and r_unk["code"] == ipc_errors.CALLER_NOT_AUTHORIZED and r_unk["data"] == {"reason": "binding-unknown"}

    app.restore_done = False
    assert handle_hello(app, base_hello, peer_public=CLIENT_PUBLIC_A)[1]["code"] == ipc_errors.DAEMON_RESTORING
    app.restore_done = True

    app.owner = None
    assert handle_hello(app, base_hello, peer_public=CLIENT_PUBLIC_A)[1]["data"] == {"reason": "owner-changed"}


def test_hello_sends_the_owner_name_only_to_a_phone_that_asks_for_it(tmp_path: Path) -> None:
    app, owner_uid, target_host, bearer = _paired_app(tmp_path)
    hello = {
        "wire": WIRE_PROTOCOL, "type": "hello", "requestId": HELLO_ID,
        "interfaceVersion": INTERFACE_VERSION, "targetHost": target_host, "bearer": bearer,
    }

    def reply(*capabilities: str) -> dict[str, Any]:
        frame = {**hello, "capabilities": list(capabilities)} if capabilities else hello
        session, ok_frame = handle_hello(app, frame, peer_public=CLIENT_PUBLIC_A)
        assert session is not None and ok_frame["ok"] is True
        return ok_frame

    app.settings_name = "alice"
    installed_phone = reply("server-stream")
    assert "ownerName" not in reply() and "ownerName" not in installed_phone
    asked = reply("server-stream", "owner-name")
    assert asked == {**installed_phone, "ownerName": "alice"}

    bare = owner_uid.removeprefix("u.")
    ids = (owner_uid, bare, f"user:{owner_uid}", bare.replace("-", ""), "u.11111111-2222-4333-8444-abcdefabcdef")
    for unusable in (None, "", "  ", "user:", *ids, *(value.upper() for value in ids)):
        app.settings_name = unusable
        assert reply("server-stream", "owner-name") == installed_phone, unusable
    for name in ("u.alice", "Alice", "小星"):
        app.settings_name = name
        assert reply("server-stream", "owner-name")["ownerName"] == name


def test_the_daemon_names_the_owner_as_the_pc_account_page_does(tmp_path: Path) -> None:
    bind_home_identity(tmp_path)
    app = SimpleNamespace(mobe_home=tmp_path, owner=TEST_OWNER)
    assert _ForwardingOpsMixin.mobile_owner_name(app) == TEST_OWNER
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({**json.loads(settings.read_text()), "username": "renamed"}))
    assert _ForwardingOpsMixin.mobile_owner_name(app) == "renamed"


def test_rpc_admission_gates_revision_identity_limits_and_error_mapping(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)
    calls: list[tuple[str, dict[str, Any]]] = []

    def _status_ping(method: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((method, dict(params)))
        return {"running": True, "version": "0.5.5.5", "phase": "reconciled"}

    def _send(method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        calls.append((method, dict(params)))
        return {
            "ok": True, "actingPrincipal": canonical_user_uri(TEST_OWNER),
            "operationId": OP_KEY, "conversationId": GROUP_ID, "messageId": "m_1",
            "deliveries": [
                {"target": GROUP_ID, "messageId": "m_1", "conversationId": GROUP_ID, "accepted": True, "queued": False}
            ],
        }

    app.handle = _status_ping
    app.submit_message = _send
    session, ok_frame = handle_hello(
        app,
        {
            "wire": WIRE_PROTOCOL, "type": "hello", "requestId": HELLO_ID,
            "interfaceVersion": 1, "targetHost": target_host, "bearer": bearer,
        },
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None
    revs = {m["name"]: m["revision"] for m in ok_frame["methods"]}
    post_rev = revs["conversations.post"]

    for target in ("user:u.ou_" + "a" * 32, "user:u.00000000-0000-4000-8000-000000000001"):
        params = {"to": [target], "message": "hello", "summary": "hello", "idempotencyKey": OP_KEY}
        request = _rpc("message.send", params, rev=revs["message.send"], op_key=OP_KEY)
        denied, close = handle_rpc_request(app, session, request)
        assert not close and denied["dispatch"] == "not-dispatched"
        assert denied["code"] == ipc_errors.INVALID_ARGUMENT
        assert calls == []

    resp, close = handle_rpc_request(app, session, _rpc("agent.list", {}))
    assert not close and resp["code"] == ipc_errors.METHOD_NOT_FOUND and resp["data"] is None

    for gated in ("agent.destroy.preview", "agent.model.configure", "agent.reset.preview", "autoupdate.configure",
                  "autoupdate.check", "config.get", "daemon.proxy.get", "management.adapter.remove.preview",
                  "message.member_delivery.retry", "mobile.pair.confirm", "mobile.pair.reject", "page.methods", "page.open", "user.device.approve", "user.profile.set",
                  "user.provider.list", "userKey.sign"):
        resp, close = handle_rpc_request(app, session, _rpc(gated, {}))
        assert not close and resp["code"] == ipc_errors.METHOD_NOT_FOUND and resp["dispatch"] == "not-dispatched"

    for field in sorted(FORBIDDEN_IDENTITY_FIELDS):
        r, _ = handle_rpc_request(app, session, _rpc("conversations.list", {field: "spoofed"}))
        assert r["code"] == ipc_errors.INVALID_ARGUMENT and r["data"] == {"field": field}

    huge = {**POST_PARAMS, "message": "x" * (MAX_REQUEST_PARAMS_BYTES + 32)}
    assert handle_rpc_request(app, session, _rpc("conversations.post", huge, rev=post_rev, op_key=OP_KEY))[0]["code"] == ipc_errors.INVALID_ARGUMENT
    assert handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, op_key=OP_KEY))[0]["data"] == {"field": "revision"}
    assert handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev=post_rev, op_key="short"))[0]["data"] == {"field": "operationKey"}

    stale_rev, _ = handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev="sha256:" + ("0" * 64), op_key=OP_KEY))
    assert stale_rev["code"] == ipc_errors.VERSION_MISMATCH and stale_rev["dispatch"] == "not-dispatched"
    assert stale_rev["data"] == {"method": "conversations.post", "expected": post_rev, "received": "sha256:" + ("0" * 64)}
    assert calls == []

    read_stale, _ = handle_rpc_request(app, session, _rpc("daemon.status", {}, rev="sha256:" + ("0" * 64)))
    assert read_stale["ok"] is True and read_stale["dispatch"] == "dispatched"

    post_ok, _ = handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev=post_rev, op_key=OP_KEY))
    assert post_ok["ok"] is True and calls[-1][1]["from"] == canonical_user_uri(TEST_OWNER)

    app.submit_message = lambda *_a, **_kw: (_ for _ in ()).throw(
        DaemonRequestError("CONVERSATION_NOT_FOUND", "missing /Users/secret/path $MOBE_TOKEN", data={"conversationId": GROUP_ID})
    )
    decl_resp, decl_close = handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev=post_rev, op_key=OP_KEY))
    assert not decl_close and decl_resp["code"] == "CONVERSATION_NOT_FOUND"
    assert decl_resp["dispatch"] == "dispatched" and "/Users/secret" not in decl_resp["message"]
    assert "$MOBE_TOKEN" not in decl_resp["message"] and decl_resp["data"] == {"conversationId": GROUP_ID}
    sanitized_err = error_frame(
        request_id=RPC_ID, code="CONVERSATION_NOT_FOUND", message="missing /Users/secret/path $MOBE_TOKEN",
        data={"conversationId": GROUP_ID, "filePath": "/Users/secret/cred.json", "detail": "at /etc/mobe $HOME"},
    )
    assert sanitized_err["data"] == {"conversationId": GROUP_ID, "detail": "at <redacted> <redacted>"}

    app.submit_message = lambda *_a, **_kw: (_ for _ in ()).throw(ipc_errors.DaemonRestoringError("restoring"))
    rest_resp, rest_close = handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev=post_rev, op_key=OP_KEY))
    assert not rest_close and rest_resp["code"] == ipc_errors.DAEMON_RESTORING and rest_resp["dispatch"] == "not-dispatched"

    app.submit_message = lambda *_a, **_kw: (_ for _ in ()).throw(ipc_errors.IpcTimeoutError("timed out"))
    to_resp, to_close = handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev=post_rev, op_key=OP_KEY))
    assert to_close and to_resp["code"] == ipc_errors.IPC_TIMEOUT and to_resp["dispatch"] == "unknown"

    app.submit_message = lambda *_a, **_kw: (_ for _ in ()).throw(ipc_errors.DaemonUnavailableError("down"))
    unavail_resp, unavail_close = handle_rpc_request(app, session, _rpc("conversations.post", POST_PARAMS, rev=post_rev, op_key=OP_KEY))
    assert unavail_close and unavail_resp["code"] == ipc_errors.DAEMON_UNAVAILABLE and unavail_resp["dispatch"] == "unknown"

    app.handle = lambda _m, _p: {"running": True, "version": "0.5.5.5", "phase": "invalid-phase"}
    bad_res, bad_close = handle_rpc_request(app, session, _rpc("daemon.status", {}))
    assert bad_close and bad_res["code"] == "INVALID_RESPONSE" and bad_res["dispatch"] == "unknown"


def test_bound_owner_reads_and_posts_to_the_same_group(golden_daemon, monkeypatch) -> None:
    pc = group_daemon(partial(golden_daemon, bound_owner=True), monkeypatch)
    app = pc.app
    owner_uid = app.trusted_owner_uid()
    assert owner_uid
    host = derive_target_host(owner_uid, VECTOR_SERVER_PUBLIC)
    bearer = _pair(app, owner_uid, host)
    monkeypatch.setattr(app, "mobile_forwarding_server_public", lambda: VECTOR_SERVER_PUBLIC)
    session, hello = handle_hello(
        app, {
            "wire": WIRE_PROTOCOL, "type": "hello", "requestId": HELLO_ID,
            "interfaceVersion": INTERFACE_VERSION, "targetHost": host, "bearer": bearer,
        },
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None
    revisions = {item["name"]: item["revision"] for item in hello["methods"]}
    group = pc.create(["alpha"])["conversationId"]

    def call(method: str, params: dict[str, Any], **metadata: str) -> dict[str, Any]:
        result, close = handle_rpc_request(app, session, _rpc(method, params, **metadata))
        assert not close and result["ok"], result.get("code")
        return result["result"]

    listed = call("conversations.list", {"kinds": ["direct", "group"]})
    assert group in {row["conversationId"] for row in listed["conversations"]}
    target = {"conversationId": group}
    assert call("conversations.get", target)["self"] == canonical_user_uri(app.owner)
    names = {row["targetUri"]: row.get("displayName") for row in call("targets", {"kind": "agent"})["targets"]}
    assert names and all(isinstance(name, str) and name for name in names.values())
    picked = sorted(names)[0]
    fresh = {"to": [picked], "message": "hi", "summary": "hi", "idempotencyKey": "op_" + ("n" * 25)}
    started = call("message.send", fresh, rev=revisions["message.send"], op_key=fresh["idempotencyKey"])
    assert [row["target"] for row in started["deliveries"]] == [picked]
    named = {**fresh, "conversationId": "new-chat-tab", "idempotencyKey": "op_" + ("t" * 25)}
    tabbed = call("message.send", named, rev=revisions["message.send"], op_key=named["idempotencyKey"])
    assert tabbed["deliveries"][0]["target"] == picked
    direct = call("conversations.list", {"kinds": ["direct"]})["conversations"]
    assert direct and {row["peer"] for row in direct} <= set(names)
    posted = call("conversations.post", {**POST_PARAMS, **target}, rev=revisions["conversations.post"], op_key=OP_KEY)
    assert posted["operationId"] == OP_KEY
    history = call("conversations.history", {**target, "mode": "tail"})
    rows = [row for row in history["entries"] if row["messageId"] == posted["messageId"]]
    assert len(rows) == 1 and rows[0]["from"] == canonical_user_uri(app.owner)


def test_targets_is_admitted_read_only_for_agents_with_the_caller_supplied_by_the_pc(tmp_path: Path) -> None:
    app, _owner_uid, target_host, bearer = _paired_app(tmp_path)
    seen: list[dict[str, Any]] = []
    row = {
        "targetKind": "agent", "targetUri": "agent:alice:node:worker", "actor": "agent:alice:node:worker",
        "status": "online", "deliverable": True, "agentId": "a." + ("w" * 26), "displayName": "worker",
    }

    def _targets(params: dict[str, Any]) -> dict[str, Any]:
        seen.append(dict(params))
        return {"targets": [row]}

    app.list_message_targets = _targets
    session, ok_frame = handle_hello(
        app,
        {
            "wire": WIRE_PROTOCOL, "type": "hello", "requestId": HELLO_ID,
            "interfaceVersion": INTERFACE_VERSION, "targetHost": target_host, "bearer": bearer,
        },
        peer_public=CLIENT_PUBLIC_A,
    )
    assert session is not None
    listed = next(item for item in ok_frame["methods"] if item["name"] == "targets")
    assert listed["mutates"] is False and listed["callable"] is True
    assert listed["paramsSchema"]["properties"] == {"kind": {"const": "agent"}}
    assert listed["paramsSchema"]["required"] == ["kind"]
    assert "targets" not in LEGACY_VERIFIED_WRITES

    answered, close = handle_rpc_request(app, session, _rpc("targets", {"kind": "agent"}))
    assert not close and answered["ok"] is True and answered["result"] == {"targets": [row]}
    assert seen == [{"kind": "agent"}]

    for field in sorted(FORBIDDEN_IDENTITY_FIELDS):
        refused, _ = handle_rpc_request(app, session, _rpc("targets", {"kind": "agent", field: "user:evil"}))
        assert refused["code"] == ipc_errors.INVALID_ARGUMENT and refused["data"] == {"field": field}
        assert refused["dispatch"] == "not-dispatched"
    for params in ({"kind": "agent", "org": "o.x"}, {"kind": "user"}, {"kind": None}, {}):
        narrowed, narrowed_close = handle_rpc_request(app, session, _rpc("targets", params))
        assert not narrowed_close and narrowed["code"] == ipc_errors.INVALID_ARGUMENT
        assert narrowed["dispatch"] == "not-dispatched"
    keyed, _ = handle_rpc_request(app, session, _rpc("targets", {"kind": "agent"}, op_key=OP_KEY))
    assert keyed["code"] == ipc_errors.INVALID_ARGUMENT and keyed["data"] == {"field": "operationKey"}
    assert seen == [{"kind": "agent"}]
