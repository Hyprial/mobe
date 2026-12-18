"""A local UID receipt and a remote return have independent evidence."""

from contextlib import contextmanager
from dataclasses import replace
import hashlib
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users.peer import DirectMessages, Route
from mobe.core.app.composition.cell_delivery import approval
from mobe.core.domain.messaging.inbox import MemoryDeliveryTransport
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.identity import EncryptionKey
from mobe.kernel import canonical_agent_uri, reply_message_id
from tests.daemon.transport.inbox.test_direct_peer import Bus
from tests.daemon.transport.inbox.test_user_return import ASKER, HERE, THERE, UID, answer, question
from tests.daemon.transport.inbox.test_zenoh_inbox_integration import _actor_owned_sender

AGENT = canonical_agent_uri("alice", THERE, "a." + "a" * 26)


class Network(Bus):
    def __init__(self):
        super().__init__()
        self.drop = False
        self.offline = False
        self.on_response = None

    def query(self, key, frame, **options):
        if self.offline:
            return []
        samples = super().query(key, frame, **options)
        if self.on_response:
            self.on_response(self)
        return [] if self.drop and len(self.frames) % 2 == 0 else samples


@pytest.fixture
def homes(tmp_path, monkeypatch):
    from mobe.core.app.application.messaging.direct_users import owner

    @contextmanager
    def login(app):
        if not app.auth:
            raise ValueError("stale login")
        yield app.generation

    monkeypatch.setattr(approval, "owner_login", login)
    monkeypatch.setattr(owner, "machine_fingerprint", lambda: "test")
    monkeypatch.setattr(owner, "owner_devices", lambda app, org: tuple(app.directory))
    monkeypatch.setattr(owner, "routes_for", lambda app, **options: app.routes)
    bus = Network()
    members, devices, apps = [], [], []
    for idx, node in enumerate((THERE, HERE)):
        root = tmp_path / str(idx)
        root.mkdir(mode=0o700)
        uid = node[2:]
        box = EncryptionKey.Store(
            state_dir=root, kind="user", subject=UID[2:], device_uid=uid, fingerprint="test",
        )
        key = box.ensure()
        members.append(dict(
            deviceId=node, owner="alice", uid=UID, serverPublic="s"+node, masterPublic="m"+node,
            addedAt="seat", aclAddedAt="acl", revision="a"*64, state="active",
        ))
        devices.append(SimpleNamespace(
            device_id=node, device_uid=uid, server_public="s"+node, client_public="m"+node,
            owner="alice", key_generation=1, encryption_key_id=key["keyId"], encryption_public_key=key["publicKey"],
        ))
        apps.append(SimpleNamespace(
            node_id=node, owner="alice", state_dir=root, user_id=UID[2:], user_issuer="https://issuer.invalid",
            generation=1, auth=True, _bound_inbox_uid=lambda: UID, _log=lambda *a, **kw: None,
            _inbox=_actor_owned_sender(root / "inbox", MemoryDeliveryTransport()),
        ))
    view = dict(spaceId="space", tailnetId="network", tailnetRevision=1, revision="a"*64, members=members)
    try:
        for i, app in enumerate(apps):
            app.routes = (Route("org", view, members[i], members[1-i]),)
            app.directory = list(devices)
            app.box = devices[i]
            actor = AGENT.rsplit(":", 1)[1]
            app.agents = SimpleNamespace(get=lambda uri: SimpleNamespace(
                uri=AGENT, owner="alice", machine=THERE, agent_id=actor,
            ))
            app._published_chat_directory = lambda: {"targets": [dict(
                targetKind="agent", targetUri=AGENT, agentId=actor, actor=AGENT, deliverable=True, orgs=["org"],
            )]}
            app.dm = DirectMessages(app, bus, KeySpace(), access=approval.OwnerTransferAccess(app))
            app.dm.bind_receiver(app._inbox.receive)
            app.exchange = owner.OwnerExchange(app.dm)
        yield *apps, bus
    finally:
        for app in apps:
            if hasattr(app, "exchange"):
                app.exchange.close()
            app._inbox.close()


def original(a, b, *, proof=True, origin=HERE, label="original"):
    sent = replace(
        question(), message_id=label, conversation_id="dialog-" + label,
        recipient=AGENT,
    )
    if proof:
        assert b._inbox.submit(sent, defer_direct=True).accepted
    assert a._inbox.receive(replace(sent, origin_node=origin)).accepted
    response = replace(
        answer(), sender=AGENT, message_id=reply_message_id(label),
        idempotency_key="reply:" + label, conversation_id=sent.conversation_id,
        summary="sent",
        payload=(
            b'{"message":"ready","origin":{"via":"session"},"replyTo":"'
            + label.encode() + b'"}'
        ),
    )
    assert a._inbox.submit(replace(response, origin_node=None), defer_direct=True).accepted
    assert a._inbox.receive(response).accepted
    assert a._inbox.ack(AGENT, sent.message_id).acknowledged
    assert a._inbox.ack(ASKER, response.message_id).acknowledged
    return response


def test_original_device_receives_a_local_owner_reply_once_after_loss_and_restart(homes):
    from mobe.core.app.application.messaging.direct_users.owner import OwnerExchange

    a, b, bus = homes
    reply = original(a, b)
    bus.offline = True
    a.exchange.sync()
    assert not b._inbox.has_received(reply.message_id)
    bus.offline = False
    bus.drop = True
    a.exchange.sync()
    assert b._inbox.retained_body(reply.message_id) == reply
    assert len(bus.frames) == 2
    a.exchange.close()
    a.exchange = OwnerExchange(a.dm)
    bus.drop = False
    a.exchange.sync()
    assert len(bus.frames) == 4
    a.exchange.close()
    a.exchange = OwnerExchange(a.dm)
    a.exchange.sync()
    assert len(bus.frames) == 4
    assert [m.message_id for m in b._inbox.pending_messages(ASKER)] == [reply.message_id]
    assert not any(secret in data for data in bus.frames for secret in (b"ready", ASKER.encode(), AGENT.encode()))


def test_one_organization_route_failure_does_not_skip_another(homes, monkeypatch):
    a, _b, _bus = homes
    first, second = a.routes[0], replace(a.routes[0], org="second-org")
    a.routes = (first, second)
    calls = []

    def returns(route):
        calls.append(route.org)
        if route.org == first.org:
            raise ValueError("first route unavailable")

    monkeypatch.setattr(a.exchange, "_returns", returns)
    a.exchange.sync()
    assert calls == [first.org, second.org]


def test_one_return_failure_does_not_block_later_records(homes, monkeypatch):
    a, b, bus = homes
    reply = original(a, b)
    digest = hashlib.sha256(reply.payload).hexdigest()
    monkeypatch.setattr(
        a._inbox,
        "owner_returns",
        lambda **_criteria: ((1, reply.message_id, "original", digest), (2, reply.message_id, "original", digest)),
    )
    attempts = []

    def send(*_args):
        attempts.append(True)
        if len(attempts) == 1:
            raise ValueError("first return unavailable")

    monkeypatch.setattr(a.exchange, "_send", send)
    a.exchange.sync()
    assert len(attempts) == 2
    assert not bus.frames


def test_pending_return_does_not_transfer_to_a_new_login_generation(homes):
    a, b, bus = homes
    reply = original(a, b)
    bus.offline = True
    a.exchange.sync()
    assert not bus.frames
    bus.offline = False
    a.generation = 2
    a.exchange.sync()
    assert not bus.frames
    assert not b._inbox.has_received(reply.message_id)


def test_new_login_generation_can_return_new_reply_after_old_pending_is_fenced(homes):
    a, b, bus = homes
    old_reply = original(a, b, label="old-original")
    bus.offline = True
    a.exchange.sync()
    bus.offline = False
    a.generation = 2
    new_reply = original(a, b, label="new-original")
    a.exchange.sync()
    assert bus.frames
    assert b._inbox.has_received(new_reply.message_id)
    assert not b._inbox.has_received(old_reply.message_id)


@pytest.mark.parametrize("condition", [
    "absent", "wrong-device", "removed", "sender-logged-out", "recipient-logged-out", "other-issuer",
    "changed-key", "ambiguous", "unpublished", "relogin", "revoked", "replayed-proof", "changed-scope",
])
def test_no_reply_without_current_device_and_original(homes, condition):
    a, b, bus = homes
    reply = original(a, b, proof=condition != "absent", origin=THERE if condition == "wrong-device" else HERE)
    if condition == "removed":
        b.routes = ()
    elif condition == "sender-logged-out":
        a.auth = False
    elif condition == "recipient-logged-out":
        b.auth = False
    elif condition == "other-issuer":
        b.user_issuer += "/other"
    elif condition == "changed-key":
        a.directory[1].encryption_key_id = "x25519:" + "5"*32
    elif condition == "ambiguous":
        a.directory.append(a.box)
    elif condition == "unpublished":
        b._published_chat_directory = lambda: {"targets": []}
    elif condition == "relogin":
        bus.on_response = lambda _: setattr(b, "generation", 2)
    elif condition == "revoked":
        bus.on_response = lambda _: setattr(a, "routes", ())
    elif condition == "changed-scope":
        bus.on_response = lambda _: setattr(a.box, "key_generation", 2)
    elif condition == "replayed-proof":
        def interrupt(_):
            a.auth = False
        bus.on_response = interrupt
        a.exchange.sync()
        assert len(bus.frames) == 1
        bus.on_response = None
        bus.swap = True
        a.auth = True
    a.exchange.sync()
    assert not b._inbox.has_received(reply.message_id)
    assert a._inbox.retained_body(reply.message_id) == reply


def test_duplicate_with_changed_body_cannot_confirm_or_replace_the_original(homes):
    a, b, bus = homes
    reply = original(a, b)
    a.exchange.sync()
    assert b._inbox.receive(reply, require_original=True).duplicate
    for forged in (
        replace(reply, payload=reply.payload.replace(b"ready", b"changed")),
        replace(reply, summary="elsewhere"), replace(reply, created_at_ms=reply.created_at_ms + 1),
        replace(reply, sender=AGENT.replace("alice", "other")),
        replace(reply, origin_node=HERE), replace(reply, conversation_id="changed"),
    ):
        assert not b._inbox.receive(forged, require_original=True).acknowledged
    assert b._inbox.retained_body(reply.message_id) == reply
    assert not list(b.exchange._answer("", bus.frames[1]))


def test_missing_or_conflicting_sender_copy_discloses_no_reply_text(homes):
    a, b, bus = homes
    reply = original(a, b, proof=False)
    different = replace(question(), recipient=AGENT, payload=b'{"message":"other"}')
    b._inbox.submit(different, defer_direct=True)
    a.exchange.sync()
    assert len(bus.frames) == 1
    assert not b._inbox.has_received(reply.message_id)


def test_changed_device_does_not_inherit_an_unconfirmed_return(homes):
    a, b, bus = homes
    reply = original(a, b)
    bus.offline = True
    a.exchange.sync()
    bus.offline = False
    b.box.key_generation += 1
    a.exchange.sync()
    assert bus.frames == []
    assert not b._inbox.has_received(reply.message_id)


def test_own_account_device_rejects_unknown_or_altered_packet(homes):
    a, b, bus = homes
    original(a, b)
    a.exchange.sync()
    data = bus.frames[0]
    for frame in (
        b"", b"[]", data.replace(b"/v1", b"/v2"),
        data[:16] + (b"b" if data[16] == ord("a") else b"a") + data[17:],
        data + b" ", b"{"*1048577, b"["*2000+b"]"*2000,
    ):
        assert not list(b.exchange._answer("", frame))
