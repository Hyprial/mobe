"""A local UID receipt and a remote return have independent evidence."""

from contextlib import contextmanager
from dataclasses import replace
import hashlib
import sqlite3
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users.peer import DirectMessages, Route
from mobe.core.app.composition.cell_delivery import approval
from mobe.core.domain.messaging.inbox import MemoryDeliveryTransport
from mobe.core.domain.messaging.interface import DEFAULT_HOLD_TTL_MS
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import canonical_agent_uri, MachineIdentity, reply_message_id
from mobe.identity import EncryptionKey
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
    monkeypatch.setattr(owner, "machine_identity", lambda: MachineIdentity("known", "test", "test"))
    monkeypatch.setattr(owner, "owner_devices", lambda app, org: tuple(app.directory))
    monkeypatch.setattr(owner, "routes_for", lambda app, **options: app.routes)
    bus = Network()
    members, devices, apps = [], [], []
    for idx, node in enumerate((THERE, HERE)):
        root = tmp_path / str(idx)
        root.mkdir(mode=0o700)
        uid = node[2:]
        box = EncryptionKey.Store(
            state_dir=root, kind="user", subject=UID[2:], device_uid=uid,
            identity=MachineIdentity("known", "test", "test"),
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
            _log_trace=lambda *a, **kw: None,
            _require_orgfs_runtime=lambda: SimpleNamespace(facade=SimpleNamespace(
                spaces=lambda: (SimpleNamespace(space_id="space"),),
            )),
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


def original(a, b, *, proof=True, origin=HERE, label="original", created=None):
    created = created or time.time_ns() // 1_000_000
    sent = replace(
        question(), created_at_ms=created, message_id=label, conversation_id="dialog-" + label,
        recipient=AGENT,
    )
    if proof:
        assert b._inbox.submit(sent, defer_direct=True).accepted
    assert a._inbox.receive(replace(sent, origin_node=origin)).accepted
    response = replace(
        answer(), created_at_ms=created, sender=AGENT, message_id=reply_message_id(label),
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


def test_return_to_an_unlisted_device_beside_a_listed_one(homes, monkeypatch):
    """One device of the space is known from the signed list, the owner's other one only from the fetched roster."""
    from mobe.core.app.application.messaging import direct_users
    from mobe.core.app.application.messaging.direct_users import owner, peer

    a, b, bus = homes
    space = SimpleNamespace(space_id="space", name="group-org")
    third = dict(
        a.routes[0].local, deviceId="d." + "c" * 32, owner="carol", uid="u.ou_" + "9" * 32,
        serverPublic="s-third", masterPublic="m-third", addedAt="third-seat", aclAddedAt="third-acl",
    )
    view = dict(a.routes[0].view, authorityDeviceId=third["deviceId"])
    view["members"] = [*view["members"], third]
    monkeypatch.setattr(direct_users, "_admission_scope", lambda _fs, name: (name, "network", None))
    monkeypatch.setattr(owner, "routes_for", peer.routes_for)
    for app in (a, b):
        own = app.routes[0].local
        targets = [row | {"orgs": ["group-org"]} for row in app._published_chat_directory()["targets"]]
        app._published_chat_directory = lambda targets=targets: {"targets": targets}
        app._require_orgfs_runtime = lambda: SimpleNamespace(facade=SimpleNamespace(spaces=lambda: [space]))
        app._dm_roster = lambda _network, _space: view
        app._listed_dm_roster = lambda _network, _space, own=own, **_options: {
            **view, "complete": False, "members": [own, third | {"pair": ("f" * 64, 1)}],
        }
        forms = {route.peer["deviceId"]: "pair" if route.view.get("pair") else "fetched"
                 for owned in (True, False)
                 for route in peer.routes_for(app, owner_devices=owned)}
        assert forms == {app.routes[0].peer["deviceId"]: "fetched", third["deviceId"]: "pair"}
    reply = original(a, b)
    a.exchange.sync()
    a.exchange.sync()
    assert b._inbox.retained_body(reply.message_id) == reply
    assert len(bus.frames) == 2


def test_return_failure_logs_the_reason_at_growing_steps(homes, monkeypatch):
    """The mutation this kills drops reason-change deduplication or recovery clear."""
    a, b, _bus = homes
    original(a, b)
    logs = []
    a._log_trace = lambda *args, **kwargs: logs.append((args, kwargs))
    monkeypatch.setattr(a.exchange, "_send", lambda *_args: (_ for _ in ()).throw(ValueError()))
    a.exchange.sync()
    a.exchange.sync()
    monkeypatch.setattr(a.exchange, "_send", lambda *_args: (_ for _ in ()).throw(OSError()))
    a.exchange.sync()
    monkeypatch.setattr(a.exchange, "_send", a.exchange.__class__._send.__get__(a.exchange))
    a.exchange.sync()
    a.exchange.sync()
    assert [(args[1], kwargs.get("peerDevice"), kwargs["reason"]) for args, kwargs in logs] == [
        ("group.application.route", HERE, "refused"),
        ("group.application.route", HERE, "refused"),
        ("group.application.route", HERE, "unavailable"),
        ("group.application.route", HERE, "clear"),
    ]


def test_replies_past_the_hold_window_do_not_delay_a_new_one(homes):
    """The mutation this kills reads expired replies again after an upgrade."""
    a, b, _bus = homes
    old = time.time_ns() // 1_000_000 - DEFAULT_HOLD_TTL_MS - 60_000
    expired = [original(a, b, label=f"old-{index}", created=old) for index in range(40)]
    reply, logs = original(a, b, label="fresh"), []
    a._log_trace = lambda *args, **kwargs: logs.append((args, kwargs))
    a.exchange.sync()
    assert b._inbox.has_received(reply.message_id)
    assert not any(b._inbox.has_received(item.message_id) for item in expired)
    assert logs == []


def test_steady_new_replies_do_not_hold_back_one_that_failed_once(homes, monkeypatch):
    a, b, _bus = homes
    first, real_send = original(a, b, label="first"), a.exchange._send
    monkeypatch.setattr(a.exchange, "_send", lambda *_args: (_ for _ in ()).throw(OSError()))
    a.exchange.sync()
    monkeypatch.setattr(a.exchange, "_send", real_send)
    for index in range(16):
        original(a, b, label=f"new-{index}")
    a.exchange.sync()
    assert b._inbox.has_received(first.message_id)


def test_many_failing_replies_do_not_hold_back_a_new_one(homes, monkeypatch):
    a, b, _bus = homes
    for index in range(20):
        original(a, b, label=f"stuck-{index}")
    real_send = a.exchange._send

    def send(link, purpose, item, body):
        if item["original"].startswith("stuck"):
            raise ValueError()
        return real_send(link, purpose, item, body)

    monkeypatch.setattr(a.exchange, "_send", send)
    a.exchange.sync()
    a.exchange.sync()
    reply = original(a, b, label="new")
    a.exchange.sync()
    assert b._inbox.has_received(reply.message_id)


@pytest.mark.parametrize("error, reason", [
    (sqlite3.OperationalError("database is locked"), "unavailable"),
    (HandoffError("owner login unavailable"), "encryption_or_login"),
])
def test_a_local_failure_is_not_logged_as_a_refusal(homes, monkeypatch, error, reason):
    a, b, _bus = homes
    original(a, b)
    logs = []
    a._log_trace = lambda *args, **kwargs: logs.append(kwargs["reason"])
    monkeypatch.setattr(a.exchange, "_send", lambda *_args: (_ for _ in ()).throw(error))
    a.exchange.sync()
    assert logs == [reason]


def test_different_failures_on_one_route_are_logged_together(homes, monkeypatch):
    a, b, _bus = homes
    original(a, b, label="one"), original(a, b, label="two")
    logs = []
    a._log_trace = lambda *args, **kwargs: logs.append((args, kwargs))

    def send(_link, _purpose, item, _body):
        raise OSError() if item["original"] == "one" else ValueError()

    monkeypatch.setattr(a.exchange, "_send", send)
    for _ in range(4):
        a.exchange.sync()
    assert [fields["reason"] for _args, fields in logs] == ["refused,unavailable"] * 3


def _second_organization(a, b):
    """Both devices also share a second organization with its own space."""
    for app in (a, b):
        home = app.routes[0]
        app.routes = (home, replace(home, org="second-org", view={**home.view, "spaceId": "second-space"}))
        app._require_orgfs_runtime = lambda: SimpleNamespace(facade=SimpleNamespace(
            spaces=lambda: tuple(SimpleNamespace(space_id=name) for name in ("space", "second-space", "third-space")),
        ))
    return a.routes[1]


@pytest.mark.parametrize("outage", [False, True])
def test_reply_sent_over_the_other_organization_is_never_logged_as_expired(homes, monkeypatch, outage):
    from mobe.core.app.application.messaging.direct_users import owner

    a, b, _bus = homes
    second = _second_organization(a, b)
    third = replace(second, org="third-org", view={**second.view, "spaceId": "third-space"})
    a.routes = routes = (second, third, a.routes[0])
    published = owner._published
    monkeypatch.setattr(owner, "_published", lambda app, route, *args, **kwargs: (
        route.org == "org" and published(app, route, *args, **kwargs)
    ))
    logs = []
    a._log_trace = lambda *args, **kwargs: logs.append(kwargs["reason"])
    reply = original(a, b, label="shared")
    a.exchange.sync()
    assert b._inbox.has_received(reply.message_id)
    later = SimpleNamespace(**vars(time))
    later.time_ns = lambda: time.time_ns() + (DEFAULT_HOLD_TTL_MS + 60_000) * 1_000_000
    monkeypatch.setattr(owner, "time", later)
    if outage:
        a.routes = routes[2:]
        a.exchange.sync()
        a.routes = routes
    a.exchange.sync()
    assert logs == []
    a.exchange.sync()
    assert not a.exchange.delivered[HERE]


@pytest.mark.parametrize("published_first", [True, False])
@pytest.mark.parametrize("both", [True, False])
def test_two_shared_organizations_send_once_without_a_warning(homes, monkeypatch, published_first, both):
    from mobe.core.app.application.messaging.direct_users import owner

    a, b, _bus = homes
    home = a.routes[0]
    other = _second_organization(a, b)
    a.routes = (home, other) if published_first else (other, home)
    published = owner._published
    monkeypatch.setattr(owner, "_published", lambda app, route, *args, **kwargs: (
        (both or route.org == home.org) and published(app, replace(route, org=home.org), *args, **kwargs)
    ))
    monkeypatch.setattr(owner, "owner_devices", lambda app, _org: tuple(app.directory))
    real_send, sends, logs = a.exchange._send, [], []
    monkeypatch.setattr(a.exchange, "_send", lambda *args: (sends.append(args[2]["original"]), real_send(*args))[1])
    a._log_trace = lambda *args, **kwargs: logs.append((args, kwargs))
    reply = original(a, b, label="shared")
    for _ in range(3):
        a.exchange.sync()
    assert b._inbox.has_received(reply.message_id)
    assert sends == ["shared"] and logs == []


def test_changed_roster_does_not_send_confirmed_replies_again(homes, monkeypatch):
    a, b, _bus = homes
    original(a, b, label="stuck"), original(a, b, label="good")
    real_send, sends = a.exchange._send, []

    def send(link, purpose, item, body):
        sends.append(item["original"])
        if item["original"] == "stuck":
            raise ValueError()
        return real_send(link, purpose, item, body)

    monkeypatch.setattr(a.exchange, "_send", send)
    a.exchange.sync()
    routes, a.routes = a.routes, ()
    a.exchange.sync()
    a.routes = tuple(replace(route, view={**route.view, "revision": "b" * 64}) for route in routes)
    a.exchange.sync()
    assert sends == ["stuck", "good", "stuck"]


def test_stuck_return_does_not_clear_route_after_good_rows(homes, monkeypatch):
    a, b, _bus = homes
    original(a, b, label="stuck")
    replies = [original(a, b, label=f"good-{index}") for index in range(5)]
    real_send = a.exchange._send
    logs = []
    a._log_trace = lambda *args, **kwargs: logs.append((args, kwargs))

    def send(link, purpose, item, body):
        if item["original"] == "stuck":
            raise ValueError("temporary failure")
        return real_send(link, purpose, item, body)

    monkeypatch.setattr(a.exchange, "_send", send)
    for _ in range(6):
        a.exchange.sync()
    assert all(b._inbox.has_received(reply.message_id) for reply in replies)
    assert [fields["reason"] for _args, fields in logs] == ["refused"] * 3


def test_replies_that_pass_the_hold_window_are_reported_and_left_behind(homes, monkeypatch):
    """The mutation this kills waits for the query to return rows it already leaves out."""
    from mobe.core.app.application.messaging.direct_users import owner

    a, b, _bus = homes
    replies = [original(a, b, label=f"expired-{index}") for index in range(2)]
    real_send, logs = a.exchange._send, []
    a._log_trace = lambda *args, **kwargs: logs.append((args, kwargs))
    monkeypatch.setattr(a.exchange, "_send", lambda *_args: (_ for _ in ()).throw(ValueError()))
    a.exchange.sync()
    later = SimpleNamespace(**vars(time))
    later.time_ns = lambda: time.time_ns() + (DEFAULT_HOLD_TTL_MS + 60_000) * 1_000_000
    monkeypatch.setattr(owner, "time", later)
    monkeypatch.setattr(a.exchange, "_send", real_send)
    for _ in range(3):
        a.exchange.sync()
    assert [fields["reason"] for _args, fields in logs] == ["refused", "reply_expired", "clear"]
    assert logs[1][1]["count"] == 2
    assert not any(b._inbox.has_received(reply.message_id) for reply in replies)
    waiting, = a.exchange.returns.values()
    assert not (waiting.rows or waiting.tried or waiting.failed) and waiting.cursor > 0


@pytest.mark.parametrize("last", ["stuck-last", "good-last"])
def test_new_login_fences_only_the_first_undelivered_reply(homes, monkeypatch, last):
    """The mutation this kills lets a later reply replace or clear the pending marker."""
    a, b, _bus = homes
    head, tail = original(a, b, label="stuck-head"), original(a, b, label=last)
    real_send = a.exchange._send

    def send(link, purpose, item, body):
        if item["original"].startswith("stuck"):
            raise ValueError("temporary failure")
        return real_send(link, purpose, item, body)

    monkeypatch.setattr(a.exchange, "_send", send)
    a.exchange.sync()
    monkeypatch.setattr(a.exchange, "_send", real_send)
    a.generation = 2
    a.exchange.sync()
    assert b._inbox.has_received(tail.message_id)
    assert not b._inbox.has_received(head.message_id)


def test_removed_route_drops_rotation_and_trace_state(homes, monkeypatch):
    a, b, _bus = homes
    original(a, b, label="removed")
    a._log_trace = lambda *args, **kwargs: None
    monkeypatch.setattr(a.exchange, "_send", lambda *_args: (_ for _ in ()).throw(ValueError()))
    a.exchange.sync()
    assert a.exchange.returns
    a.routes = ()
    a._require_orgfs_runtime = lambda: SimpleNamespace(facade=SimpleNamespace(spaces=lambda: ()))
    a.exchange.sync()
    assert not a.exchange.returns
    assert not any(key[0].startswith("owner-") for key in getattr(a, "_direct_route_trace", {}))


def test_name_form_agent_is_rejected_by_the_id_form_check(homes):
    from mobe.core.app.application.messaging.direct_users.peer import _published

    a, _b, _bus = homes
    name_form = canonical_agent_uri("alice", THERE, "worker")
    assert not _published(a, a.routes[0], name_form, incoming=False)


def test_one_organization_route_failure_does_not_skip_another(homes, monkeypatch):
    a, b, _bus = homes
    original(a, b)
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
        lambda *, after, **_criteria: tuple(
            (position, reply.message_id, "original", digest, reply.created_at_ms)
            for position in (1, 2) if position > after
        ),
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


def test_one_failed_return_does_not_block_twenty_later_rows(homes, monkeypatch):
    """The mutation this kills restores the old first-failure blocking window."""
    a, b, _bus = homes
    original(a, b, label="poison")
    replies = [original(a, b, label=f"reply-{index}") for index in range(20)]
    real_send = a.exchange._send

    def send(link, purpose, item, body):
        if item["original"] == "poison":
            raise ValueError("temporary failure")
        return real_send(link, purpose, item, body)

    monkeypatch.setattr(a.exchange, "_send", send)
    for _ in range(8):
        a.exchange.sync()
    assert all(b._inbox.has_received(reply.message_id) for reply in replies)


def test_twenty_failed_returns_do_not_block_five_later_rows(homes, monkeypatch):
    a, b, _bus = homes
    failed = [original(a, b, label=f"poison-{index}") for index in range(20)]
    replies = [original(a, b, label=f"reply-{index}") for index in range(5)]
    real_send = a.exchange._send

    def send(link, purpose, item, body):
        if item["original"].startswith("poison-"):
            raise ValueError("temporary failure")
        return real_send(link, purpose, item, body)

    monkeypatch.setattr(a.exchange, "_send", send)
    for _ in range(8):
        a.exchange.sync()
    assert all(b._inbox.has_received(reply.message_id) for reply in replies)
    assert not any(b._inbox.has_received(reply.message_id) for reply in failed)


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
