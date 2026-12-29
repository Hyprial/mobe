"""#3182. Phone protocol checks against isolated group daemons, without a physical iOS app."""

from functools import partial

import pytest

from mobe.core.edge.api.request_catalog.mobile import MobileAccessError, handle_hello, handle_rpc_request
from mobe.core.edge.api.request_catalog.mobile.codec import derive_target_host
from mobe.core.edge.api.request_catalog.mobile.wire import INTERFACE_VERSION, WIRE_PROTOCOL
from mobe.kernel import ipc_errors
from tests.daemon.conversations.group_requests.group_request_support import OWNER, group_daemon
from tests.support.golden.app import golden_daemon as golden_daemon

from ..support import CLIENT_PUBLIC_A, VECTOR_SERVER_PUBLIC
from ..test_wire_admission import HELLO_ID, OP_KEY, POST_PARAMS, _pair, _rpc


def _computer(factory, monkeypatch, server):
    pc = group_daemon(partial(factory, bound_owner=True), monkeypatch)
    monkeypatch.setattr(pc.app, "mobile_forwarding_server_public", lambda: server)
    owner = pc.app.trusted_owner_uid()
    host = derive_target_host(owner, server)
    return pc, host, _pair(pc.app, owner, host)


def _open(pc, host, bearer):
    return handle_hello(
        pc.app,
        {
            "wire": WIRE_PROTOCOL,
            "type": "hello",
            "requestId": HELLO_ID,
            "interfaceVersion": INTERFACE_VERSION,
            "targetHost": host,
            "bearer": bearer,
        },
        peer_public=CLIENT_PUBLIC_A,
    )


def _call(pc, session, frame):
    answer, close = handle_rpc_request(pc.app, session, frame)
    assert not close and answer["ok"], answer.get("code")
    return answer["result"]


def _post(hello, group, key):
    rev = next(m["revision"] for m in hello["methods"] if m["name"] == "conversations.post")
    params = {**POST_PARAMS, "conversationId": group, "idempotencyKey": key}
    return _rpc("conversations.post", params, rev=rev, op_key=key)


def _history(group):
    return _rpc("conversations.history", {"conversationId": group, "mode": "tail"})


def _desktop_ids(pc, group):
    params = {**pc.caller(OWNER), "conversationId": group, "mode": "tail"}
    return _ids(pc.app.handle("conversations.history", params, _trusted_message_origin="ipc"))


def _ids(result):
    return [row["messageId"] for row in result["entries"]]


def test_reconnect_keeps_one_group_post_and_revoke_cuts_only_the_selected_pc(golden_daemon, monkeypatch):
    """G16, F30.06. The same phone is paired with two computers of one owner."""
    left, host_a, key_a = _computer(golden_daemon, monkeypatch, VECTOR_SERVER_PUBLIC)
    right, host_b, key_b = _computer(golden_daemon, monkeypatch, "nodekey:" + "2" * 64)
    assert host_a != host_b
    assert left.app.trusted_owner_uid() == right.app.trusted_owner_uid()
    group_a = left.create(["alpha"])["conversationId"]
    group_b = right.create(["alpha"])["conversationId"]
    first, hello_a = _open(left, host_a, key_a)
    kept, hello_b = _open(right, host_b, key_b)
    assert first is not None and kept is not None
    post = _post(hello_a, group_a, OP_KEY)
    entry = _call(left, first, post)["messageId"]
    again, _ = _open(left, host_a, key_a)
    assert again is not None
    assert _call(left, again, post)["messageId"] == entry
    assert _ids(_call(left, again, _history(group_a))).count(entry) == 1
    before = _desktop_ids(left, group_a)
    assert before.count(entry) == 1

    left.app.mobile_access_store().revoke(owner_uid=left.app.trusted_owner_uid(), client_public=CLIENT_PUBLIC_A)
    for session, request in [(first, _history(group_a)), (again, _post(hello_a, group_a, "op_" + "x" * 25))]:
        refused, _ = handle_rpc_request(left.app, session, request)
        assert refused["code"] == ipc_errors.CALLER_NOT_AUTHORIZED
        assert refused["data"] == {"reason": "binding-revoked"}
    assert _open(left, host_a, key_a)[0] is None
    assert _desktop_ids(left, group_a) == before
    other = _call(right, kept, _post(hello_b, group_b, "op_" + "y" * 25))["messageId"]
    assert _ids(_call(right, kept, _history(group_b))).count(other) == 1
    assert _open(right, host_b, key_b)[0] is not None


def test_replacing_pending_request_invalidates_old_code_before_approval(golden_daemon, monkeypatch):
    """F30.04. Replacing a pending code must not authorize an earlier request."""
    pc = group_daemon(partial(golden_daemon, bound_owner=True), monkeypatch)
    owner = pc.app.trusted_owner_uid()
    host = derive_target_host(owner, VECTOR_SERVER_PUBLIC)
    store = pc.app.mobile_access_store()
    old = store.create(owner_uid=owner, target_host=host)
    args = dict(
        target_host=host, client_public=CLIENT_PUBLIC_A,
        tunnel_public=CLIENT_PUBLIC_A, expected_target_host=host,
    )
    store.handle_pair_request(installation_name="Phone", secret=old.secret, **args)
    assert store.handle_pair_status(secret=old.secret, **args).bearer is None
    new = store.create(owner_uid=owner, target_host=host)
    store.handle_pair_request(installation_name="Phone", secret=new.secret, **args)
    assert store.handle_pair_status(secret=new.secret, **args).bearer is None
    store.confirm(owner_uid=owner, client_public=CLIENT_PUBLIC_A)
    with pytest.raises(MobileAccessError) as exc:
        store.handle_pair_status(secret=old.secret, **args)
    assert exc.value.code == ipc_errors.PREVIEW_EXPIRED
    assert store.handle_pair_status(secret=new.secret, **args).bearer is not None
