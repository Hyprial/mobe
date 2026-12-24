"""Run both sides of the encrypted endpoint against a controlled sidecar port.

Decision record (S6 slice A3, 2026-12-22):
- ``pair`` and ``people`` tests drive ``DirectMessages`` over the in-memory
  ``Bus`` double to inspect raw ciphertext frames and swap receipts; they never
  open a transport session.
- ``legacy_delivery`` opens a real loopback transport session and now runs on
  both python and rust through ``open_transport_session``.
"""

from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest
from tests.support.golden.app import golden_daemon as golden_daemon

from mobe.core.app.application.messaging.direct_users.peer import routes_for
from mobe.core.domain.messaging.inbox import DEFAULT_HOLD_TTL_MS, InboxService, MemoryDeliveryTransport
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.edge.adapters.transport.user_delivery.transport import (
    ZenohUserDeliveryEndpoint, ZenohUserDeliveryTransport,
)
from mobe.core.runtime.ports.interface import LEGACY_USER_DELIVERY_ABSENT, UserDeliveryRequest
from tests.daemon.transport.inbox.test_user_direct import ALICE, BOB, question
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    open_transport_session,
    require_transport_impl,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


class Bus:
    def __init__(self):
        self.handlers = {}
        self.frames = []
        self.swap = False

    def declare_query_handler(self, key, handler):
        self.handlers[key] = handler
        return SimpleNamespace(close=lambda: self.handlers.pop(key))

    def query(self, key, frame, **options):
        self.frames.append(frame)
        answers = list(self.handlers[key](key, frame))
        if not answers:
            return []
        if not self.swap:
            self.last = answers[0][1]
        return [SimpleNamespace(payload=self.last)]


class Box:
    def __init__(self):
        self.boxes = {}

    def dm_seal(self, params, **kwargs):
        token = f"box{len(self.boxes)}"
        self.boxes[token] = params
        return {"ciphertext": token}

    def dm_open(self, params, **kwargs):
        stored = self.boxes[params["ciphertext"]]
        for key in ("revision", "tailnetRevision", "purpose", "spaceId", "tailnetId"):
            if stored[key] != params[key]:
                raise ValueError("wrong context")
        for key in ("MasterPublic", "ServerPublic"):
            if stored["self" + key] != params["peer" + key] or stored["peer" + key] != params["self" + key]:
                raise ValueError("wrong peer")
        return {key: stored[key] for key in ("binding", "payload")}


@pytest.fixture
def pair(tmp_path, monkeypatch):
    from mobe.core.app.application.messaging.direct_users import peer

    session = Bus()
    box = Box()
    first, second = [
        {"uid": address[5:], "state": "active", "revision": "a"*64, "deviceId": node,
         "masterPublic": "master-" + node, "serverPublic": "server-" + node,
         "addedAt": "seat-" + node, "aclAddedAt": "acl-" + node}
        for node, address in (("device-a", ALICE), ("device-b", BOB))
    ]
    view = {"tailnetId": "net", "spaceId": "space", "tailnetRevision": 1,
            "revision": "a"*64, "members": [first, second]}
    apps = []
    for local, remote in ((first, second), (second, first)):
        node = local["deviceId"]
        app = SimpleNamespace(
            node_id=node, _device_keys=box, _bound_inbox_uid=lambda local=local: local["uid"],
            _inbox=InboxService(tmp_path / node, MemoryDeliveryTransport()),
            routes=(peer.Route("org", view, local, remote),),
        )
        app.dm = peer.DirectMessages(app, session, KeySpace())
        app.dm.bind_receiver(app._inbox.receive)
        app.dm.start()
        apps.append(app)
    monkeypatch.setattr(peer, "routes_for", lambda app, **_: app.routes)
    try:
        yield *apps, session
    finally:
        for app in apps:
            app.dm.close()
            app._inbox.close()


def test_sealed_two_way_and_replayed_id(pair):
    first, second, bus = pair
    question_a = replace(question(), reply_device=first.routes[0].pin, created_at_ms=time.time_ns() // 1_000_000)
    assert first.dm.deliver(question_a)
    assert first.dm.deliver(question_a)
    assert not first.dm.deliver(replace(question_a, payload=b'{"message":"changed"}'))
    assert not first.dm.deliver(replace(question_a, sender=BOB))
    assert len(second._inbox.pending_messages(BOB)) == 1
    back = replace(question_a, message_id="return", sender=BOB, recipient=ALICE, reply_device=second.routes[0].pin)
    assert second.dm.deliver(back)
    assert [m.message_id for m in first._inbox.pending_messages(ALICE)] == ["return"]
    assert all(b"question" not in frame and ALICE.encode() not in frame for frame in bus.frames)


@pytest.mark.parametrize(("delay", "expected"), [(21.0, True), (36.0, False)])
def test_receipt_waits_for_remote_roster_checks(pair, monkeypatch, delay, expected):
    first, second, bus = pair
    query = bus.query

    def delayed(key, frame, **options):
        answers = query(key, frame, **options)
        return answers if options["timeout"] >= delay else []

    monkeypatch.setattr(bus, "query", delayed)
    msg = replace(question(), reply_device=first.routes[0].pin, created_at_ms=time.time_ns() // 1_000_000)
    confirmed = first.dm.deliver(msg)
    assert [m.message_id for m in second._inbox.pending_messages(BOB)] == [msg.message_id]
    assert confirmed is expected
    assert len(bus.frames) == 1


def test_receiver_only_rechecks_the_addressed_space(pair, monkeypatch):
    from mobe.core.app.application.messaging.direct_users import peer

    first, second, bus = pair
    reads = []
    spaces = [SimpleNamespace(name="group-" + key, space_id=key) for key in ("earlier", "space")]
    fs = SimpleNamespace(spaces=lambda: spaces)
    for app in (first, second):
        app._require_orgfs_runtime = lambda: SimpleNamespace(facade=fs)
        app._dm_roster = lambda network, space: None

    def roster(app, facade, space, *, report_outage, errors=None):
        reads.append((app.node_id, space))
        if space == "space":
            return app.routes[0].view
        return None

    monkeypatch.setattr(peer, "verified_roster", roster)
    monkeypatch.setattr(peer, "routes_for", routes_for)
    msg = replace(question(), reply_device=first.routes[0].pin, created_at_ms=time.time_ns() // 1_000_000)
    assert first.dm.deliver(msg)
    assert [space for node, space in reads if node == second.node_id] == ["space"] * 3
    assert [space for node, space in reads if node == first.node_id] == ["earlier", "space", "space"]
    reads.clear()
    assert list(second.dm._answer("", bus.frames[0].replace(b'"space"', b'"absent"'))) == []
    assert reads == []


def test_swapped_receipt_revocation_and_third_party(pair):
    first, second, bus = pair
    msg = replace(question(), reply_device=first.routes[0].pin, created_at_ms=time.time_ns() // 1_000_000)
    assert first.dm.deliver(msg)
    bus.swap = True
    assert not first.dm.deliver(replace(msg, message_id="other"))
    second.routes = ()
    assert not first.dm.deliver(msg)
    assert not first.dm.deliver(replace(msg, recipient="user:u.ou_" + "e"*32))
    assert not first.dm.deliver(replace(msg, reply_device="stranger"))
    first.routes = ()
    assert not first.dm.deliver(msg)

@pytest.fixture
def people(golden_daemon, monkeypatch, request):
    from mobe.core.app.application.messaging.direct_users import peer
    from mobe.core.app.composition.conversations import compose_conversation_recorder
    from tests.daemon.acceptance.acceptance_support import attach_cell_orgfs
    from tests.support.golden import app as golden

    session = Bus()
    box = Box()
    devices = [
        {"uid": address[5:], "state": "active", "revision": "a"*64, "deviceId": node,
         "owner": "same-display", "masterPublic": "master-" + node, "serverPublic": "server-" + node,
         "addedAt": "seat-" + node, "aclAddedAt": "acl-" + node}
        for node, address in (("device-a", ALICE), ("device-b", BOB))
    ]
    view = {"tailnetId": "net", "spaceId": "space", "tailnetRevision": 1,
            "revision": "a"*64, "members": devices}
    apps = []
    for local, remote in (devices, devices[::-1]):
        monkeypatch.setattr(golden, "OWNER_UID", local["uid"][2:])
        daemon = golden_daemon(bound_owner=True, node=local["deviceId"], id_form=getattr(request, "param", False))
        app = daemon.app
        assert app._bound_inbox_uid() == local["uid"]
        attach_cell_orgfs(app, monkeypatch)
        assert compose_conversation_recorder(app, start=False, clock_ms=daemon.clock.ms)
        monkeypatch.setattr(app, "_device_keys", box, raising=False)
        app._test_routes = (peer.Route("org", view, local, remote),)
        app._direct_messages = peer.DirectMessages(app, session, KeySpace())
        app._direct_messages.bind_receiver(app._inbox.receive)
        app._direct_messages.start()
        app._local_delivery._direct_user = app._direct_messages.deliver
        apps.append(app)
    monkeypatch.setattr(peer, "routes_for", lambda app, **_: app._test_routes)
    yield apps
    for app in apps:
        app._direct_messages.close()
        app._direct_messages = None


@pytest.fixture(params=IMPLEMENTATIONS)
def legacy_delivery(actor_host, tmp_path, request):
    impl = require_transport_impl(request.param)
    receiver = ReceiverUserDelivery(
        node_id="receiver", owns=lambda owner: owner in (ALICE[5:], BOB[5:]),
        ledger=UserDeliveryLedger(tmp_path / "deliveries.json"),
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    keys = KeySpace()
    with closing(open_transport_session(impl)) as session:
        with closing(ZenohUserDeliveryEndpoint(session, actor, keys=keys)):
            transport = ZenohUserDeliveryTransport(session, keys=keys, receipt_timeout=1)
            control = UserDeliveryRequest("control", "key", BOB[5:], "alice/one", "body", "dc")
            assert transport.legacy_receipt(control).code == LEGACY_USER_DELIVERY_ABSENT
            yield Mock(spec_set=ZenohUserDeliveryTransport, wraps=transport)


def test_verified_accounts_share_both_directions_and_history(people, legacy_delivery, monkeypatch):
    from tests.daemon.conversations.user_target.user_target_support import conversation_entries, operator_send

    first, second = people
    assert first.mobe_home != second.mobe_home
    for app in people:
        monkeypatch.setattr(app, "_user_delivery", legacy_delivery)
    sent = []
    for app, sender, target, text in (
        (first, ALICE, BOB, "first question"), (second, BOB, ALICE, "second reply"),
    ):
        rows = app.handle("targets", {"kind": "user"})["targets"]
        peer_row, = [row for row in rows if row["targetUri"] == target]
        assert peer_row["status"] == "unknown" and peer_row["orgs"] == ["org"]
        receipt = operator_send(app, target, text, text=text, sender=sender)
        delivery, = receipt["deliveries"]
        legacy_delivery.legacy_receipt.assert_not_called()
        assert receipt["ok"] and delivery["accepted"] and delivery["queued"]
        pending, = app._inbox.outbox_items()
        assert pending.message.message_id == receipt["messageId"]
        app._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
        assert operator_send(app, target, text, text=text, sender=sender)["messageId"] == receipt["messageId"]
        sent.append((receipt["messageId"], sender, target, text))
        legacy_delivery.legacy_receipt.assert_not_called()
        legacy_delivery.deliver.assert_not_called()
    for app, uid in zip(people, (ALICE, BOB), strict=True):
        for _ in range(2):
            rows = conversation_entries(app, uid, receipt["conversationId"])
            assert sorted((row["messageId"], row["from"], row["to"], row["message"]) for row in rows) == sorted(sent)
            result = app._conversation_recorder.run_once()
            assert not result.failed and not result.unavailable
        assert not app._inbox.pending_messages(uid)
        assert not app._inbox.outbox_items()


@pytest.mark.parametrize("other_receipt", [False, True])
def test_human_dm_does_not_consult_legacy_agent_delivery(people, monkeypatch, other_receipt):
    from uuid import NAMESPACE_URL, uuid5

    from mobe.core.domain.messaging.inbox import SubmissionResult
    from mobe.core.runtime.ports.interface import UserDeliveryResult
    from mobe.kernel import ipc_errors
    from tests.daemon.conversations.user_target.user_target_support import conversation_entries, operator_send

    first, second = people
    operation = "shared-operation"
    key = f"key-{operation}:{BOB}:0"
    legacy_id = str(uuid5(NAMESPACE_URL, f"mobe:send:{key}"))
    expected = str(uuid5(NAMESPACE_URL, f"mobe:dm:{ALICE}:{key}"))
    queries = []

    def unknown(request):
        queries.append(request.message_id)
        return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)

    monkeypatch.setattr(first._user_delivery, "legacy_receipt", unknown, raising=False)
    if other_receipt:
        monkeypatch.setattr(
            first._inbox, "submission_result_for_message",
            lambda mid: SubmissionResult(mid, accepted=True, queued=False) if mid == legacy_id else None,
        )
    for _ in range(2):
        sent = operator_send(first, BOB, operation, sender=ALICE)
        assert sent["ok"] and sent["messageId"] == expected
    assert not queries and not first._user_delivery.requests
    pending, = first._inbox.outbox_items()
    first._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    row, = conversation_entries(second, BOB, sent["conversationId"])
    assert (row["messageId"], row["from"], row["to"]) == (expected, ALICE, BOB)


def test_direct_user_send_reports_content_refusal_without_queuing(people, monkeypatch):
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    inbox = first._inbox
    submit = inbox.submit
    generation = inbox.generation
    with monkeypatch.context() as patch:
        patch.setattr(inbox, "submit", lambda item, **kwargs: submit(
            replace(item, summary=7), **kwargs,
        ))
        refused = operator_send(first, BOB, "content-refusal", sender=ALICE)

    delivery, = refused["deliveries"]
    assert refused["ok"] is False
    assert (delivery["accepted"], delivery["queued"], delivery["code"]) == (
        False, False, "INBOX_CONTENT_INVALID",
    )
    assert not inbox.outbox_items()
    assert not second._inbox.pending_messages(BOB)
    assert inbox.generation == generation
    retried = operator_send(first, BOB, "content-refusal", sender=ALICE)
    assert retried["ok"] is True
    assert retried["messageId"] == refused["messageId"]
    pending, = inbox.outbox_items()
    assert pending.message.message_id == retried["messageId"]


def test_missing_current_binding_never_calls_push(people):
    from mobe.kernel import DaemonRequestError, ipc_errors
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    first._test_routes = ()
    with pytest.raises(DaemonRequestError) as exc:
        operator_send(first, BOB, "absent", sender=ALICE)
    assert exc.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not first._user_delivery.requests and not first._inbox.outbox_items()
    assert not second._inbox.pending_messages(BOB)


def test_account_changed_after_authentication_does_not_select_a_push_route(people, monkeypatch):
    from mobe.kernel import DaemonRequestError, ipc_errors
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    authenticate = first._authenticated_message_caller

    def change_binding(*args, **kwargs):
        caller = authenticate(*args, **kwargs)
        monkeypatch.setattr(first, "_bound_inbox_uid", lambda: "u.ou_" + "c" * 32)
        return caller

    monkeypatch.setattr(first, "_authenticated_message_caller", change_binding)
    with pytest.raises(DaemonRequestError) as exc:
        operator_send(first, BOB, "changed", sender=ALICE)
    assert exc.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not first._user_delivery.requests and not first._inbox.outbox_items()
    assert not second._inbox.pending_messages(BOB)


def test_replay_key_cannot_change_body_or_conversation(people):
    from mobe.kernel import DaemonRequestError, ipc_errors

    app, _ = people
    params = {"from": ALICE, "to": [BOB], "message": "body", "summary": "s", "idempotencyKey": "once"}
    sent = app.handle("message.send", params)
    for changed in ({"message": "other"}, {"conversationId": "another"}):
        with pytest.raises(DaemonRequestError) as exc:
            app.handle("message.send", {**params, **changed})
        assert exc.value.code == ipc_errors.INVALID_ARGUMENT
    pending, = app._inbox.outbox_items()
    assert pending.message.message_id == sent["messageId"]


def _roster(apps, *, bob=None, **view):
    """Both homes read the same later roster; ``bob`` changes that user's device row."""

    for app in apps:
        app._test_routes = tuple(
            replace(route, view={**route.view, **view}, **{
                side: {**row, **(bob or {})} if row["uid"] == BOB[5:] else row
                for side, row in (("local", route.local), ("peer", route.peer))
            }) for route in app._test_routes
        )


def _retry(app):
    pending, = app._inbox.outbox_items()
    app._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)


LATER = {"tailnetRevision": 2, "revision": "b" * 64}
REPLACED = {
    "another-organization": {"spaceId": "other"},
    "another-network": {"tailnetId": "other"},
    "another-device": {"bob": {"deviceId": "device-c", "masterPublic": "master-c", "serverPublic": "server-c"}},
    "another-master-key": {"bob": {"masterPublic": "master-c"}},
    "another-server-key": {"bob": {"serverPublic": "server-c"}},
    "joined-again": {"bob": {"addedAt": "seat-later", "aclAddedAt": "acl-later"}},
    "joined-again-with-the-same-keys": {"bob": {"deviceId": "device-c"}},
}


@pytest.mark.parametrize("change", REPLACED.values(), ids=REPLACED.keys())
def test_outbox_does_not_reseal_after_an_org_or_seat_change(people, change):
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    sent = operator_send(first, BOB, "pin", sender=ALICE)
    before = first._test_routes, second._test_routes
    _roster(people, **{**LATER, **change})
    _retry(first)
    pending, = first._inbox.outbox_items()
    assert pending.message.message_id == sent["messageId"]
    assert not first._direct_messages.deliver(pending.message)
    assert not second._inbox.pending_messages(BOB)
    first._test_routes, second._test_routes = before
    assert first._direct_messages.deliver(pending.message)


@pytest.mark.parametrize("unverified", ["sender", "receiver", "both"])
def test_a_message_waits_while_the_current_roster_does_not_verify_the_device(people, unverified):
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    sent = operator_send(first, BOB, "removed", sender=ALICE)
    before = first._test_routes, second._test_routes
    if unverified != "receiver":
        first._test_routes = ()
    if unverified != "sender":
        second._test_routes = ()
    _retry(first)
    assert [item.message.message_id for item in first._inbox.outbox_items()] == [sent["messageId"]]
    assert not second._inbox.pending_messages(BOB)
    first._test_routes, second._test_routes = before
    _retry(first)
    assert [row.message_id for row in second._inbox.pending_messages(BOB)] == [sent["messageId"]]


@pytest.mark.parametrize("change", [LATER, {"revision": "c" * 64}], ids=["another-device", "directory"])
@pytest.mark.parametrize("lost", ["offline", "receipt"])
def test_a_queued_message_survives_an_unrelated_roster_change(people, monkeypatch, change, lost):
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    sent = operator_send(first, BOB, "while-away", sender=ALICE)
    session = first._direct_messages.session
    query = session.query

    def silent(key, frame, **options):
        if lost == "receipt":
            query(key, frame, **options)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(session, "query", silent)
        _retry(first)
    assert len(second._inbox.pending_messages(BOB)) == (lost == "receipt")
    assert first._inbox.outbox_items()

    _roster(people, **change)
    _retry(first)

    assert [row.message_id for row in second._inbox.pending_messages(BOB)] == [sent["messageId"]]
    assert not first._inbox.outbox_items()


def test_a_reply_reaches_the_asker_after_an_unrelated_roster_change(people):
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    sent = operator_send(first, BOB, "ask", sender=ALICE)
    _retry(first)
    _roster(people, **LATER)
    answer = second.handle("message.reply", {
        "from": BOB, "messageId": sent["messageId"], "message": "answer", "summary": "answer",
    })
    assert answer["replied"]
    if answer["queued"]:
        _retry(second)
    assert [row.message_id for row in first._inbox.pending_messages(ALICE)] == [answer["replyMessageId"]]


@pytest.mark.parametrize("changed", [False, True])
def test_a_message_queued_by_an_earlier_build_is_delivered_or_reported(people, monkeypatch, changed):
    from mobe.core.app.application.messaging.direct_users import peer
    from tests.daemon.conversations.user_target.user_target_support import conversation_entries, operator_send

    first, second = people
    with monkeypatch.context() as patch:
        patch.setattr(peer.Route, "seat_pin", peer.Route.pin)
        sent = operator_send(first, BOB, "earlier-build", sender=ALICE)
    pending, = first._inbox.outbox_items()
    assert pending.message.reply_device == first._test_routes[0].pin != first._test_routes[0].seat_pin
    if changed:
        _roster(people, **LATER)
    _retry(first)
    assert len(second._inbox.pending_messages(BOB)) == (not changed)
    if changed:
        assert first._inbox.outbox_items()
        first._inbox.retry_due(now_ms=pending.message.created_at_ms + DEFAULT_HOLD_TTL_MS + 60_000)
    assert not first._inbox.outbox_items()
    row, = conversation_entries(first, ALICE, sent["conversationId"])
    assert row["deliveryReceipt"] == ("expired" if changed else "delivered")


@pytest.mark.parametrize("changed", [False, True])
def test_a_message_an_earlier_build_received_is_acknowledged_without_a_second_copy(people, monkeypatch, changed):
    from mobe.core.app.application.messaging.direct_users import peer
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    class Earlier(peer.Route):
        seat_pin = peer.Route.pin

    first, second = people
    route, = second._test_routes
    attempts = []
    session = first._direct_messages.session
    query = session.query

    def receipt_lost(key, frame, **options):
        assert query(key, frame, **options)
        return []

    def watched(key, frame, **options):
        attempts.append(query(key, frame, **options))
        return attempts[-1]

    with monkeypatch.context() as patch:
        patch.setattr(second, "_test_routes", (Earlier(route.org, route.view, route.local, route.peer),))
        sent = operator_send(first, BOB, "received-before-the-upgrade", sender=ALICE)
        patch.setattr(session, "query", receipt_lost)
        _retry(first)
    earlier, = second._inbox.pending_messages(BOB)
    assert earlier.idempotency_key.startswith(f"dm:{second._test_routes[0].pin}:")
    queued, = first._inbox.outbox_items()
    assert queued.message.reply_device == first._test_routes[0].seat_pin
    monkeypatch.setattr(session, "query", watched)

    if changed:
        _roster(people, **LATER)
    _retry(first)

    assert [row.message_id for row in second._inbox.pending_messages(BOB)] == [sent["messageId"]]
    assert [bool(answer) for answer in attempts] == [not changed]
    assert bool(first._inbox.outbox_items()) == changed


def test_a_new_message_refused_for_another_reason_is_tried_under_one_binding(people, monkeypatch):
    from types import SimpleNamespace
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    tried = []

    def full(message):
        tried.append(message.idempotency_key)
        return SimpleNamespace(acknowledged=False, code="DELIVERY_REJECTED")

    monkeypatch.setattr(second._direct_messages, "_receive", full)
    operator_send(first, BOB, "inbox-full", sender=ALICE)
    _retry(first)

    assert tried and all(key.startswith(f"dm:{second._test_routes[0].seat_pin}:") for key in tried)
    assert not second._inbox.pending_messages(BOB)
    assert first._inbox.outbox_items()


def test_a_peer_on_an_earlier_build_exchanges_messages_both_ways(people):
    from mobe.core.app.application.messaging.direct_users import peer
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    class Earlier(peer.Route):
        seat_pin = peer.Route.pin

    first, second = people
    route, = second._test_routes
    second._test_routes = (Earlier(route.org, route.view, route.local, route.peer),)
    for app, target, sender, other in ((first, BOB, ALICE, second), (second, ALICE, BOB, first)):
        sent = operator_send(app, target, "mixed-" + sender, sender=sender)
        _retry(app)
        assert not app._inbox.outbox_items()
        assert [row.message_id for row in other._inbox.pending_messages(target)] == [sent["messageId"]]


def test_user_reply_requires_current_original_route(people):
    from mobe.kernel import DaemonRequestError, ipc_errors
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    sent = operator_send(first, BOB, "reply", sender=ALICE)
    pending, = first._inbox.outbox_items()
    first._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    params = {"from": BOB, "messageId": sent["messageId"], "message": "answer", "summary": "answer"}
    routes = second._test_routes
    second._test_routes = ()
    with pytest.raises(DaemonRequestError) as exc:
        second.handle("message.reply", params)
    assert exc.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert len(second._inbox.pending_messages(BOB)) == 1
    second._test_routes = routes
    answer = second.handle("message.reply", params)
    assert answer["replied"] and answer["acknowledged"]
    if answer["queued"]:
        pending, = second._inbox.outbox_items()
        second._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    row, = first._inbox.pending_messages(ALICE)
    assert (row.sender, row.message_id) == (BOB, answer["replyMessageId"])


def test_direct_receipt_uses_the_receiver_bound_at_startup(pair, monkeypatch):
    first, second, _ = pair
    message = replace(question(), reply_device=first.routes[0].pin, created_at_ms=time.time_ns() // 1_000_000)
    with monkeypatch.context() as scope:
        scope.setattr(second, "_inbox", None)
        assert first.dm.deliver(message)
    assert [row.message_id for row in second._inbox.pending_messages(BOB)] == [message.message_id]

@pytest.mark.parametrize("scenario", ["same", "revised", "different", "changed", "removed"])
def test_operator_send_prefers_only_current_origin_in_that_conversation(people, scenario):
    from tests.daemon.conversations.user_target.user_target_support import conversation_entries, operator_send

    first, second = people
    sent = operator_send(first, BOB, "question-first", sender=ALICE)
    pending, = first._inbox.outbox_items()
    first._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    original, = second._test_routes
    other = replace(original, peer={**original.peer, "deviceId": "other-device"})
    if scenario == "changed":
        original = replace(original, peer={**original.peer, "addedAt": "seat-later"})
    if scenario == "revised":
        _roster(people, **LATER)
        original, = second._test_routes
        other = replace(other, view=original.view)
    second._test_routes = (other,) if scenario == "removed" else (other, original)
    conversation = "another" if scenario == "different" else sent["conversationId"]
    params = {
        "from": BOB, "to": [ALICE], "summary": "answer", "message": "answer",
        "idempotencyKey": "return-answer", "conversationId": conversation,
    }
    answer = second.handle("message.send", params)
    queued, = second._inbox.outbox_items()
    assert queued.message.reply_device == (original if scenario in ("same", "revised") else other).seat_pin
    if scenario in ("same", "revised"):
        second._inbox.retry_due(now_ms=queued.next_attempt_ms + 1)
        assert second.handle("message.send", params)["messageId"] == answer["messageId"]
        rows = conversation_entries(first, ALICE, conversation)
        assert [row["message"] for row in rows if row["messageId"] == answer["messageId"]] == ["answer"]
        assert not second._inbox.outbox_items()

@pytest.mark.parametrize("mark", ["valid", "agent", "malformed", "wrong-device"])
def test_newest_local_direct_origin_cannot_repin_existing_delivery(people, mark):
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    sent = operator_send(first, BOB, "ordered-question", sender=ALICE)
    pending, = first._inbox.outbox_items()
    first._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    original, = second._test_routes
    other = replace(original, peer={**original.peer, "deviceId": "another-device"})
    second._test_routes = (original, other)
    answer = operator_send(second, ALICE, "pinned", sender=BOB)
    received, = second._inbox.pending_messages(BOB)
    marker = f"dm:{other.seat_pin}:{'0' * 64}"
    if mark == "malformed":
        marker = marker[:-1]
    elif mark == "agent":
        marker = "agent-" + marker
    later = replace(
        received, message_id="later", created_at_ms=received.created_at_ms - 1,
        origin_node=original.peer["deviceId"] if mark == "wrong-device" else other.peer["deviceId"],
        idempotency_key=marker,
    )
    assert second._inbox.receive(later).acknowledged
    assert operator_send(second, ALICE, "pinned", sender=BOB)["messageId"] == answer["messageId"]
    fresh = operator_send(second, ALICE, "fresh", sender=BOB)
    assert fresh["conversationId"] == sent["conversationId"]
    pins = {item.message.message_id: item.message.reply_device for item in second._inbox.outbox_items()}
    assert pins == {
        answer["messageId"]: original.seat_pin,
        fresh["messageId"]: (other if mark == "valid" else original).seat_pin,
    }


@pytest.mark.parametrize(("online", "wrote", "expected"), [
    ({"other-device"}, True, "other"),
    ({"other-device", "device-a"}, True, "original"),
    ({"device-a"}, False, "original"),
    (set(), True, "original"),
    (set(), False, "other"),
    (None, True, "original"),
    (None, False, "other"),
], ids=["last-writer-offline", "both-online", "no-history-first-offline", "all-offline", "all-offline-no-history",
        "presence-fails", "presence-fails-no-history"])
def test_user_message_prefers_an_online_device_and_keeps_queued_ones(people, monkeypatch, online, wrote, expected):
    from mobe.core.app.application.messaging.status.presence import _LocalPresence
    from tests.daemon.conversations.user_target.user_target_support import operator_send

    first, second = people
    if wrote:
        operator_send(first, BOB, "question", sender=ALICE)
        pending, = first._inbox.outbox_items()
        first._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    original, = second._test_routes
    other = replace(original, peer={**original.peer, "deviceId": "other-device"})
    second._test_routes = (other, original)
    routes = {"other": other, "original": original}
    current = {"names": online}

    def names():
        if current["names"] is None:
            raise RuntimeError("presence unavailable")
        return tuple(current["names"])

    directory = Mock(online_actors=names)
    monkeypatch.setattr(second, "_presence", _LocalPresence(directory, second.node_id))
    sent = operator_send(second, ALICE, "answer", sender=BOB)
    queued, = second._inbox.outbox_items()
    assert queued.message.reply_device == routes[expected].seat_pin
    current["names"] = {"other-device"} if expected == "original" else {"device-a"}
    assert operator_send(second, ALICE, "answer", sender=BOB)["messageId"] == sent["messageId"]
    kept, = second._inbox.outbox_items()
    assert kept.message.reply_device == queued.message.reply_device
