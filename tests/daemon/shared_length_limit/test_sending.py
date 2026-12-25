"""``message.send`` and ``message.reply`` check the shared length limit before any side effect."""

from __future__ import annotations

import json
import time
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.delivery.sends import _UserDeliveryMixin
from mobe.core.app.application.messaging.visibility import _MessageCaller
from mobe.core.app.runtime.forwards import _BridgeForwardsMixin
from mobe.core.app.runtime.results import _BridgeResultsMixin
from mobe.core.domain.messaging.inbox import (
    MESSAGE_FIELDS,
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    ZenohDeliveryTransport,
    check_outgoing,
    message_overflow,
)
from mobe.core.domain.messaging.inbox.actor.worker import DeliveryIoWorker
from mobe.core.domain.messaging.inbox.links.io import InboxIoError
from mobe.core.domain.messaging.interface import Alarm
from mobe.core.edge.adapters.transport.user_delivery.transport import ZenohUserDeliveryTransport
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.actor_hosts import new_actor_host

from tests.daemon.application.transport.channel.support import (
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    pending_message,
    register_member,
)

TARGET = "agent:op:node-1:bob"
KEY_ROOM = 1024 - len(f":{TARGET}:0")


def _app(tmp_path: Path):
    inbox = FakeInbox(pending_message())
    app = application(tmp_path, inbox)
    register_member(app)
    return app, inbox


def _send(app, **extra: object):
    return app.handle(
        "message.send",
        {"actor": "alice", "sessionRef": "session-1", "to": [TARGET], "message": "body",
         "summary": "S", **extra},
    )


def _reply(app, message_id: str, **extra: object):
    return app.handle(
        "message.reply",
        {"actor": "alice", "sessionRef": "session-1", "messageId": message_id, "message": "answer",
         "summary": "S", **extra},
    )


@pytest.mark.parametrize(("extra", "field", "limit"), [
    ({"conversationId": "c" * 1025}, "conversationId", 1024),
    ({"replyTo": "é" * 512 + "x"}, "replyTo", 1024),
    ({"idempotencyKey": "k" * 1025}, "idempotencyKey", 1024),
    ({"idempotencyKey": "k" * (KEY_ROOM + 1)}, "idempotencyKey", KEY_ROOM),
    ({"to": ["agent:op:node-1:" + "b" * 1025]}, "to", 1024),
    ({"topic": "é" * 1024 + "x"}, "topic", 2048),
    ({"providerMetadata": {"provider": "p" * 2049}}, "providerMetadata.provider", 2048),
], ids=["conversation", "reply-to", "key", "derived-key", "target", "topic", "provider"])
def test_an_over_long_send_is_refused_without_a_side_effect(
    tmp_path: Path, extra: dict[str, object], field: str, limit: int
) -> None:
    app, inbox = _app(tmp_path)
    before = tuple(app._dispatch_gate_conversations)

    with pytest.raises(DaemonRequestError) as refused:
        _send(app, **{"idempotencyKey": "one-key", **extra})

    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert refused.value.data == {"field": field, "maxBytes": limit}
    assert inbox.submitted == []
    assert tuple(app._dispatch_gate_conversations) == before
    assert _send(app, idempotencyKey="one-key")["ok"] is True
    assert len(inbox.submitted) == 1


@pytest.mark.parametrize("extra", [
    {"idempotencyKey": "k" * KEY_ROOM},
    {"idempotencyKey": "one-key", "conversationId": "é" * 512},
    {"idempotencyKey": "one-key", "topic": "é" * 1024},
], ids=["derived-key", "conversation", "topic"])
def test_a_send_at_the_limit_passes(tmp_path: Path, extra: dict[str, object]) -> None:
    app, inbox = _app(tmp_path)

    assert _send(app, **extra)["ok"] is True
    assert len(inbox.submitted) == 1


@pytest.mark.parametrize(("message_id", "extra", "data"), [
    ("m" * 961, {}, {"field": "messageId", "maxBytes": 960}),
    ("message-1", {"mentions": ["m" * 1025]}, {"field": "mentions", "maxBytes": 1024}),
    ("message-1", {"mentions": [f"m{n}" for n in range(257)]}, {"field": "mentions", "maxItems": 256}),
], ids=["message-id", "mention", "mention-count"])
def test_an_over_long_reply_is_refused_and_the_request_stays_pending(
    tmp_path: Path, message_id: str, extra: dict[str, object], data: dict[str, object]
) -> None:
    app, inbox = _app(tmp_path)

    with pytest.raises(DaemonRequestError) as refused:
        _reply(app, message_id, **extra)

    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert refused.value.data == data
    assert inbox.submitted == []
    assert inbox.acks == []
    assert _reply(app, "message-1")["ok"] is True
    assert len(inbox.submitted) == 1


def _outgoing(**changes) -> InboxMessage:
    return replace(pending_message(), sender=TARGET, recipient="agent:op:node-2:eve", **changes)


def _with(field: str) -> InboxMessage:
    long_id, long_name = "i" * 1025, "n" * 2049
    if hasattr(pending_message(), field):
        return replace(_outgoing(), **{field: long_id})
    bodies = {
        "replyTo": {"replyTo": long_id},
        "topic": {"topic": long_name},
        "mentions": {"mentions": [long_id]},
        "origin.onBehalfOf": {"origin": {"onBehalfOf": long_id}},
        "origin.platformMessageId": {"origin": {"platformMessageId": long_id}},
        "origin.provider": {"origin": {"provider": long_name}},
        "origin.sender.displayName": {"origin": {"sender": {"displayName": long_name}}},
        "origin.sender.platformId": {"origin": {"sender": {"platformId": long_id}}},
    }
    return _outgoing(payload=json.dumps({"message": "body", **bodies[field]}).encode())


@pytest.mark.parametrize("field", list(MESSAGE_FIELDS))
def test_a_finished_message_is_checked_field_by_field(field: str) -> None:
    found = message_overflow(_with(field))
    assert found is not None and found.field == field

    with pytest.raises(DaemonRequestError) as refused:
        check_outgoing(_with(field))

    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert refused.value.data["maxBytes"] == found.limit


def test_a_send_without_a_key_checks_the_key_the_daemon_makes(tmp_path: Path) -> None:
    app, inbox = _app(tmp_path)
    room = 1024 - len(f"{uuid4()}::0")

    with pytest.raises(DaemonRequestError) as refused:
        _send(app, to=["agent:op:node-1:" + "b" * 1000])

    assert refused.value.data == {"field": "to", "maxBytes": room}
    assert inbox.submitted == []
    assert not app._dispatch_gate_conversations


@pytest.mark.parametrize("call", ["send", "reply"])
def test_an_over_long_on_behalf_of_is_refused_before_any_side_effect(tmp_path: Path, call: str) -> None:
    app, inbox = _app(tmp_path)
    params = {"from": "user:op", "onBehalfOf": "agent:peer:node-2:" + "a" * 1010, "summary": "S"}
    params |= (
        {"to": [TARGET], "message": "body"} if call == "send"
        else {"messageId": "message-1", "message": "answer"}
    )

    with pytest.raises(DaemonRequestError) as refused:
        app.handle(f"message.{call}", params)

    assert refused.value.data == {"field": "onBehalfOf", "maxBytes": 1024}
    assert inbox.submitted == [] and inbox.acks == []


@pytest.mark.parametrize("call", ["send", "reply"])
def test_an_over_long_sender_is_refused(tmp_path: Path, monkeypatch, call: str) -> None:
    app, inbox = _app(tmp_path)
    sender = "user:" + "a" * 1025
    monkeypatch.setattr(
        app, "_authenticated_message_caller", lambda *_a, **_k: _MessageCaller(sender, sender, "operator")
    )

    with pytest.raises(DaemonRequestError) as refused:
        _send(app) if call == "send" else _reply(app, "message-1")

    assert refused.value.data == {"field": "from", "maxBytes": 1024}
    assert inbox.submitted == [] and inbox.acks == []


@pytest.mark.parametrize(("changes", "message_id", "data"), [
    ({"conversation_id": "c" * 1025}, "message-1", {"field": "conversationId", "maxBytes": 1024}),
    ({"message_id": "m" * 961}, "m" * 961, {"field": "messageId", "maxBytes": 960}),
], ids=["conversation", "message-id"])
def test_a_reply_to_an_over_long_stored_request_leaves_it_pending(
    tmp_path: Path, changes, message_id: str, data
) -> None:
    app, inbox = _app(tmp_path)
    inbox.pending = replace(inbox.pending, **changes)

    with pytest.raises(DaemonRequestError) as refused:
        _reply(app, message_id)

    assert refused.value.data == data
    assert inbox.submitted == [] and inbox.acks == []


class _Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, dict]] = []

    def log(self, level, event, **fields) -> None:
        self.lines.append((event, fields))


def test_the_inbox_does_not_queue_an_over_long_message_for_another_node(tmp_path: Path) -> None:
    log = _Log()
    with closing(InboxService(tmp_path / "inbox.db", MemoryDeliveryTransport(), node_id="node-1",
                              logger=log)) as inbox:
        message = _outgoing(conversation_id="c" * 1025)
        first, second = inbox.submit(message), inbox.submit(message)

        assert (first.accepted, first.code) == (False, ipc_errors.INVALID_ARGUMENT)
        assert second == first
        assert inbox._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
        assert [fields for event, fields in log.lines if event == "inbox.send_refused"] == [
            {"field": "conversation_id", "size": 1025, "limit": 1024}
        ]
        assert inbox.submit(replace(message, recipient="agent:op:node-1:local")).accepted


@pytest.mark.parametrize("publish", ["deliver_notice", "deliver_progress"])
def test_an_over_long_one_shot_frame_is_not_published(publish: str) -> None:
    session, presence = Mock(), Mock()
    transport = ZenohDeliveryTransport(session, presence, keys=Mock())

    assert not getattr(transport, publish)("node-2", _outgoing(conversation_id="c" * 1025))
    assert session.put.call_count == 0
    assert getattr(transport, publish)("node-2", _outgoing())
    assert session.put.call_count == 1


def test_an_automatic_reply_and_a_notice_to_the_longest_id_fit() -> None:
    original = replace(pending_message(), message_id="m" * 960)
    sent: list[InboxMessage] = []
    bridge = SimpleNamespace(
        _official_recipient=lambda recipient: recipient,
        _confirm_mechanism_answer=lambda _original, reply: sent.append(reply) or True,
    )
    _BridgeForwardsMixin._answer_mechanism_result(bridge, original, SimpleNamespace(output="done"))
    (reply,) = sent
    assert len(reply.message_id) == 36
    assert message_overflow(reply) is None

    notice = DeliveryIoWorker._alarm_notice(SimpleNamespace(_node_id="node-1"), Alarm(
        correlation_id=original.message_id, message_id=original.message_id, conversation_id="c",
        sender=TARGET, recipient="agent:op:node-2:eve", reason="r" * 4000, audience="agent",
    ))
    assert len(notice.message_id) == 36
    assert message_overflow(notice) is None
    assert b"r" * 4000 in notice.payload


def test_an_over_long_workflow_report_is_not_sent() -> None:
    session = Mock()
    app = SimpleNamespace(
        _routine_owner_notification_target=lambda: "user:u.ou_" + "1" * 32,
        _log=lambda *_args, **_fields: None,
        _user_delivery=ZenohUserDeliveryTransport(session, keys=Mock()),
    )

    with pytest.raises(InboxIoError) as refused:
        _UserDeliveryMixin._workflow_deliver_user(
            app, "user:u.ou_" + "2" * 32, "text", "workflow-1", "agent:op:node-1:" + "a" * 1025,
        )

    assert refused.value.permanent and refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert session.put.call_count == 0 and session.get.call_count == 0


def test_an_over_long_user_delivery_is_not_published_or_waited_for() -> None:
    session, log = Mock(), _Log()
    transport = ZenohUserDeliveryTransport(session, keys=Mock(), logger=log)
    request = UserDeliveryRequest("m-1", "key", "bob", "agent:" + "a" * 1025, "body", "dc")

    result = transport.deliver(request)

    assert not result.accepted and result.definitely_not_sent
    assert result.code == ipc_errors.INVALID_ARGUMENT
    assert session.put.call_count == 0 and session.get.call_count == 0
    assert log.lines == [("user-delivery.refused", {"field": "sender", "size": 1031, "limit": 1024})]


@contextmanager
def _authority(tmp_path: Path, transport: MemoryDeliveryTransport, log: _Log):
    database = tmp_path / "authority.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, transport, SimpleNamespace(publish=lambda _event: None),
        actor_host=new_actor_host(), node_id="node-1", service_options={"logger": log},
    )
    facade = DeliveryCustodyFacade(coordinator, database)
    try:
        yield facade
    finally:
        facade.close()


def _refusals(log: _Log) -> list[dict]:
    return [fields for event, fields in log.lines if event == "inbox.send_refused"]


def test_the_authority_does_not_queue_an_over_long_message_for_another_node(tmp_path: Path) -> None:
    log = _Log()
    with _authority(tmp_path, MemoryDeliveryTransport(), log) as inbox:
        message = _outgoing(conversation_id="c" * 1025)

        first, second = inbox.submit(message), inbox.submit(message)

        for result in (first, second):
            assert (result.accepted, result.code) == (False, ipc_errors.INVALID_ARGUMENT)
        assert inbox.outbox_count() == 0
        assert _refusals(log) == [{"field": "conversation_id", "size": 1025, "limit": 1024}]
        held = inbox.accept_custody(replace(message, message_id="held"), mailbox_node="node-1")
        assert (held.acknowledged, held.code) == (False, ipc_errors.INVALID_ARGUMENT)
        assert inbox.submit(_outgoing(message_id="next")).accepted
        assert inbox.outbox_count() == 1


def test_an_over_long_row_stored_before_is_still_sent(tmp_path: Path, monkeypatch) -> None:
    transport = MemoryDeliveryTransport()
    log = _Log()
    with _authority(tmp_path, transport, log) as inbox:
        stored = _outgoing(conversation_id="c" * 1025)
        with monkeypatch.context() as patch:
            patch.setattr(InboxService, "_overlong_refusal", lambda self, message: None)
            inbox.submit(stored, defer_direct=True)
        transport.set_online(stored.recipient, True)
        transport.confirm_direct(stored.message_id)

        [result] = inbox.retry_due(now_ms=inbox.outbox_item(stored.message_id).next_attempt_ms)

        assert result.accepted and not result.queued
        assert transport.delivered == [stored.message_id]
        assert inbox.outbox_count() == 0 and _refusals(log) == []


def test_an_automatic_reply_that_is_not_queued_leaves_the_request_pending(tmp_path: Path) -> None:
    log = _Log()
    original = replace(
        pending_message(), sender="agent:op:node-2:eve", recipient="agent:op:node-1:worker",
        conversation_id="c" * 1025, created_at_ms=time.time_ns() // 1_000_000,
    )
    with _authority(tmp_path, MemoryDeliveryTransport(), log) as inbox:
        assert inbox.receive(original).accepted
        bridge = SimpleNamespace(
            inbox=inbox,
            _pending_settle_results={},
            _official_recipient=lambda recipient: recipient,
            _mechanism_is_python_worker=lambda _original: True,
        )
        for name in ("_answer_mechanism_result", "_confirm_mechanism_answer"):
            setattr(bridge, name, getattr(_BridgeForwardsMixin, name).__get__(bridge))
        result = SimpleNamespace(delivery_id=original.message_id, output="done")

        acknowledged = _BridgeResultsMixin._settle_mechanism_answer(bridge, original, result, received=result)

        assert acknowledged is False
        assert bridge._pending_settle_results == {}
        assert [m.message_id for m in inbox.pending_messages(original.recipient)] == [original.message_id]
        assert inbox.outbox_count() == 0
        assert len(_refusals(log)) == 1
