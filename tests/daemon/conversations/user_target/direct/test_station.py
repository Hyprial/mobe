"""Two golden operators, real inbox authorities and a three-member in-memory mesh."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.conversations.direct import endpoint, start
from mobe.core.app.composition.conversations.direct.channel import Channel, Device
from mobe.core.app.composition.conversations.wiring import compose_conversation_recorder
from mobe.core.domain.messaging.inbox.network import stamped_network_transport
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.identity import EncryptionKey
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_surfaces.surface_support import http_call, http_server
from tests.daemon.orgfs.mesh.replication.state_support import open_state_peers, shared_space
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def mesh(tmp_path, monkeypatch):
    yield from open_state_peers(tmp_path, monkeypatch)


def _device(root, app, peer, name):
    store = EncryptionKey.Store(
        state_dir=root, kind="user", subject=app.user_id, device_uid=name * 32, fingerprint="f" * 64,
    )
    record = store.ensure()
    return Device(peer.author, peer.node_id, name * 32, record["keyId"], record["publicKey"]), store


@pytest.fixture
def pair(mesh, golden_daemon, tmp_path, monkeypatch):
    left = mesh.add("d." + "a" * 32, "user:op")
    right = mesh.add("d." + "b" * 32, "user:reader")
    third = mesh.add("d." + "c" * 32, "user:other")
    shared = shared_space(mesh, left, right, third)
    a, b = (golden_daemon(bound_owner=True, links=False, node=p.node_id) for p in (left, right))
    b.app.owner = "reader"
    b.app.user_id = "ou_" + "b" * 32
    commit_test_account(b.app.mobe_home, owner=b.app.owner, issuer=b.app.user_issuer, user_id=b.app.user_id)
    devices = [_device(tmp_path / name, d.app, p, name)
               for d, p, name in ((a, left, "a"), (b, right, "b"))]
    routes = {}
    events = []
    for idx, (daemon, peer) in enumerate(((a, left), (b, right))):
        app = daemon.app
        device, store = devices[idx]
        remote = devices[1 - idx][0]
        app._orgfs_runtime = peer.runtime
        session = mesh.network.add_node(peer.node_id)
        presence = SimpleNamespace(actor_online=lambda actor: True, online_mailboxes=lambda: ())
        recorder = compose_conversation_recorder(app, start=False, fs=peer.fs)
        assert recorder
        source = "user:" + app._bound_inbox_uid()
        routes[app] = Channel("group-" + shared, shared, app.user_issuer, source, device, remote, store)
        start(app, session, KeySpace())
        app._local_delivery._inner = stamped_network_transport(
            session, presence, origin_node=peer.node_id, direct=app._direct_users.deliver,
        )
        monkeypatch.setattr(app._direct_users, "_error", lambda action, error: events.append((action, error)))

    def membership(app, *, org=None, owner=None, node=None):
        link = routes[app]
        if (org and org != link.org) or (owner and owner != link.remote.owner) or (node and node != link.remote.node):
            return ()
        return (link,)

    monkeypatch.setattr(endpoint, "channels", membership)
    try:
        yield a, b, routes, left, right, third, events
    finally:
        for app in (a.app, b.app):
            app._direct_users.close()
            app._direct_users = None
            app._orgfs_runtime = None


def targets(app, member):
    return app.handle("targets", {"kind": "user", "directUser": member})["targets"]


def submit(app, target, member, key):
    return app.handle("message.send", {
        "from": "user:" + app.owner, "to": [{"directUser": member, "targetUri": target}],
        "message": "hello " + key, "summary": "hello", "idempotencyKey": key,
    }, _trusted_message_origin="ipc")


def test_pair_roundtrip(pair):
    a, b, routes, left, right, third, events = pair
    x, y = a.app, b.app
    first, second = routes[x].source, routes[y].source
    results = targets(x, right.author)
    assert len(results) == 1, events
    assert results[0]["targetUri"] == second
    assert not targets(x, left.author)
    assert not targets(x, third.author)
    assert not any(s.name == "mobe-chat" for s in left.fs.spaces())
    sent = submit(x, second, right.author, "one")
    assert not events
    assert sent["deliveries"][0]["queued"] is False
    assert submit(x, second, right.author, "one")["messageId"] == sent["messageId"]
    assert targets(y, first)[0]["targetUri"] == first
    reply = submit(y, first, first, "two")
    assert reply["deliveries"][0]["queued"] is False
    assert sent["conversationId"] == reply["conversationId"]
    assert not a.user_delivery.requests and not b.user_delivery.requests
    for app, mine, theirs, item in ((x, first, second, reply), (y, second, first, sent)):
        message, = app._inbox.pending_messages(mine)
        assert (message.message_id, message.sender, message.recipient) == (item["messageId"], theirs, mine)
        app._conversation_recorder.run_once()
        assert not app._inbox.pending_messages(mine)
    for app, peer in ((x, second), (y, first)):
        person = "user:" + app.owner
        answer = app.handle("conversations.list", {"from": person})
        head, = [row for row in answer["conversations"] if row.get("peer") == peer]
        assert head["kind"] == "user"
        history = app.handle("conversations.history", {"from": person, "conversationId": head["conversationId"]})
        assert {row["messageId"] for row in history["entries"]} == {sent["messageId"], reply["messageId"]}
    with pytest.raises(OrgFsError) as denied:
        third.fs.join(routes[x].space_id())
    assert denied.value.code == "not-a-member"


def test_http_requires_explicit_station_address_and_bound_sender(pair):
    a, b, routes, _, right, _, _ = pair
    server = http_server(a)
    target = routes[b.app].source
    command = {"summary": "text", "message": "hi", "idempotencyKey": "control" * 4}
    address = {"directUser": right.author, "targetUri": target}
    for invalid in ([target], [right.author], [address, address], [{**address, "from": "user:op"}]):
        assert http_call(server, "message.send", {**command, "to": invalid})[0] != 200
    assert not b.app._inbox.pending_messages(target)
    assert not a.user_delivery.requests
    status, payload = http_call(server, "message.send", {**command, "to": [address]})
    assert status == 200, payload
    item, = b.app._inbox.pending_messages(target)
    assert item.sender == routes[a.app].source
    assert item.message_id == payload["result"]["messageId"]


def test_mismatched_directory_or_account_never_sends(pair):
    a, b, routes, _, right, _, _ = pair
    x, y = a.app, b.app
    recipient = routes[y].source
    routes[y] = replace(routes[y], issuer="other")
    assert not targets(x, right.author)
    with pytest.raises(DaemonRequestError) as denied:
        submit(x, recipient, right.author, "refused")
    assert denied.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not y._inbox.pending_messages(recipient)
    assert not x._inbox.outbox_items()
    assert not a.user_delivery.requests


def test_unverified_receipt_cannot_retire_a_private_outbox(pair, monkeypatch):
    a, b, routes, _, right, _, _ = pair
    x, y = a.app, b.app
    source, target = routes[x].source, routes[y].source
    real_query = x._direct_users._query

    def lost_receipt(link, action, **fields):
        result = real_query(link, action, **fields)
        if action == "send":
            raise TimeoutError("reply lost after accepting the private message")
        return result

    with monkeypatch.context() as m:
        m.setattr(x._direct_users, "_query", lost_receipt)
        sent = submit(x, target, right.author, "lost")
    assert sent["deliveries"][0]["queued"] is True
    incoming, = y._inbox.pending_messages(target)
    pending, = x._inbox.outbox_items()
    assert pending.message.direct_device == y.node_id
    assert pending.message.message_id == incoming.message_id == sent["messageId"]
    assert not x._inbox.retire_outbox_receipt(source, incoming.message_id)
    assert x._inbox.outbox_items()
    x._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    assert not x._inbox.outbox_items()
    assert [m.message_id for m in y._inbox.pending_messages(target)] == [incoming.message_id]
    assert not a.user_delivery.requests and not b.user_delivery.requests


@pytest.mark.parametrize("change", ["offline", "unbound", "ambiguous", "wrong-uid", "removed", "wrong-chat"])
def test_changed_member_is_rechecked_before_send(pair, monkeypatch, change):
    a, b, routes, left, right, _, _ = pair
    x, y = a.app, b.app
    original = routes[y].source
    target = targets(x, right.author)[0]["targetUri"]
    assert target == original
    if change == "offline":
        y._direct_users.closed = True
    elif change == "unbound":
        monkeypatch.setattr(y, "_bound_inbox_uid", lambda: None)
    elif change == "ambiguous":
        link = routes[x]
        other = replace(link, remote=replace(link.remote, node="d." + "d" * 32))
        monkeypatch.setattr(endpoint, "channels", lambda *args, **kwargs: (link, other))
    elif change == "wrong-uid":
        target = "user:u.ou_" + "d" * 32
    elif change == "removed":
        monkeypatch.setattr(endpoint, "channels", lambda *args, **kwargs: ())
    with pytest.raises(DaemonRequestError) as denied:
        if change == "wrong-chat":
            x.handle("message.send", {
                "from": "user:" + x.owner, "to": [{"directUser": right.author, "targetUri": target}],
                "message": "hello", "summary": "hello", "idempotencyKey": "not-sent",
                "conversationId": "dc." + "d" * 26,
            }, _trusted_message_origin="ipc")
        else:
            submit(x, target, right.author, "not-sent")
    assert denied.value.code in (ipc_errors.TARGET_UNRESOLVED, ipc_errors.INVALID_ARGUMENT)
    assert not a.user_delivery.requests
    assert not x._inbox.outbox_items() and not y._inbox.pending_messages(original)
    assert not any(s.name == "mobe-chat" for s in left.fs.spaces())
