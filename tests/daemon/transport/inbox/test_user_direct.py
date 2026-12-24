"""Safety properties of cross-account direct delivery in the existing durable queue."""

from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle, InboxMessage, InboxService, MemoryDeliveryTransport,
    ZenohInboxEndpoint,
)
from mobe.core.domain.messaging.inbox.links.local_link import LocalFirstDeliveryTransport
from mobe.core.domain.messaging.inbox.links.zenoh_link import encode_delivery_frame
from mobe.kernel import DaemonRequestError, SUMMARY_MAX_BYTES

ALICE = "user:u.ou_" + "a" * 32
BOB = "user:u.ou_" + "b" * 32


def question():
    return InboxMessage(
        message_id="q", conversation_id="dc.example", sender=ALICE, recipient=BOB,
        payload=b'{"message":"question"}', intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=100,
        reply_device="device-b",
    )


@pytest.mark.parametrize(
    ("summary", "accepted"),
    [(None, True), ("更新 ✅", True), ("x" * (SUMMARY_MAX_BYTES + 1), False)],
    ids=["optional", "unicode", "limit"],
)
def test_direct_summary_on_receipt(summary, accepted):
    from mobe.core.app.application.messaging.direct_users.peer import Route, _binding

    route = Route("org", {}, {"deviceId": "device-b", "uid": BOB[5:]},
                  {"deviceId": "device-a", "uid": ALICE[5:]})
    message = replace(question(), summary=summary)
    if accepted:
        assert _binding(None, message, route, "digest", incoming=True)["messageId"] == message.message_id
    else:
        with pytest.raises(DaemonRequestError, match="must be at most"):
            _binding(None, message, route, "digest", incoming=True)


@pytest.mark.parametrize("field", [
    "message_id", "conversation_id", "sender", "recipient", "idempotency_key", "origin_node", "summary",
])
def test_received_frame_text(field):
    from mobe.core.domain.messaging.inbox.links.zenoh_link import decode_delivery_frame, encode_delivery_frame

    valid = replace(question(), reply_device=None, **{field: "更新 ✅"})
    assert decode_delivery_frame(encode_delivery_frame(valid)) == valid
    with pytest.raises(ValueError):
        decode_delivery_frame(encode_delivery_frame(replace(valid, **{field: "a\ud83d"})))


@pytest.mark.parametrize(("field", "values"), [
    *((name, (None, 123, True, [], {}))
      for name in ("message_id", "conversation_id", "sender", "recipient", "intent")),
    *((name, (123, True, [], {})) for name in ("idempotency_key", "origin_node")),
    ("created_at_ms", (None, "10", True, 1.5, [], 10**30, -10**30)),
    ("expires_at_ms", ("10", True, 1.5, [], 10**30, -10**30)),
], ids=lambda value: value if isinstance(value, str) else "values")
def test_received_frame_field_types(field, values):
    from mobe.core.domain.messaging.inbox.links.zenoh_link import decode_delivery_frame, encode_delivery_frame

    message = replace(question(), reply_device=None)
    assert decode_delivery_frame(encode_delivery_frame(message)) == message
    for value in values:
        with pytest.raises(ValueError, match=field):
            decode_delivery_frame(encode_delivery_frame(replace(message, **{field: value})))


@pytest.mark.parametrize("summary", [123, True, [], {}], ids=["number", "boolean", "list", "object"])
def test_received_frame_summary_type(summary):
    from mobe.core.domain.messaging.inbox.links.zenoh_link import decode_delivery_frame, encode_delivery_frame

    with pytest.raises(ValueError, match="summary"):
        decode_delivery_frame(encode_delivery_frame(replace(question(), reply_device=None, summary=summary)))


@pytest.mark.parametrize("path", ["inbox", "custody"])
@pytest.mark.parametrize("other", [{"summary": "a\ud83d"}, {"message_id": "a\ud83d"}, None,
                                   {"summary": 123}, {"message_id": 123}, {"idempotency_key": []},
                                   {"created_at_ms": 10**30}, {"expires_at_ms": 10**30}],
                         ids=["summary", "identifier", "summary-validation", "type", "identifier-type", "key-type", "created", "expires"])
def test_agent_messages_arrive_between_refused_ones(tmp_path, path, other, caplog, monkeypatch):
    from types import SimpleNamespace

    from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport, ZenohInboxEndpoint
    from mobe.core.domain.messaging.inbox.links import zenoh_link
    from mobe.core.domain.messaging.inbox.links.zenoh_link import encode_delivery_frame
    from mobe.kernel import ipc_errors

    agent = "agent:owner:node:helper"
    session = SimpleNamespace(**{name: lambda *_args: SimpleNamespace(close=lambda: None)
                                 for name in ("subscribe", "declare_queryable")})
    with closing(InboxService(tmp_path / "inbox.db", MemoryDeliveryTransport())) as inbox:
        endpoint = ZenohInboxEndpoint(session, inbox, agent, mailbox_node="node")
        receive = getattr(endpoint, "_on_" + path)
        calls = []
        if path == "custody":
            inbox.accept_custody = lambda message, *, mailbox_node: calls.append(message.message_id)
        normal = replace(question(), sender="agent:owner:other:asker", recipient=agent, reply_device=None, summary="更新 ✅")
        summary_case = other is None
        if summary_case:
            check_summary = zenoh_link.check_summary
            sentinel = "sample summary"

            def check(value, *, required):
                if value == sentinel:
                    raise DaemonRequestError(ipc_errors.SUMMARY_REQUIRED, "sample diagnostic")
                return check_summary(value, required=required)

            monkeypatch.setattr(zenoh_link, "check_summary", check)
            other = {"summary": sentinel}

        count = 20 if summary_case else 8
        for number in range(count):
            frame = SimpleNamespace(payload=encode_delivery_frame(
                replace(normal, **{"message_id": f"other-{number}", **other})))
            receive(frame)
            receive(SimpleNamespace(payload=encode_delivery_frame(replace(normal, message_id=f"m-{number}"))))
        refusals = [record for record in caplog.records if "inbox.content_refused" in record.message]
        assert [record.levelname for record in refusals] == ["WARNING"]
        assert not any(record.levelname == "ERROR" for record in caplog.records)
        if summary_case:
            assert "field=summary" in refusals[0].message
            assert "sample summary" not in caplog.text
            assert "sample diagnostic" not in caplog.text
        if path == "inbox":
            calls = [item.message_id for item in inbox.pending_messages(agent)]
        assert calls == [f"m-{number}" for number in range(count)]
        endpoint.close()


@pytest.mark.parametrize(("summary", "accepted"), [(None, True), ("更新 ✅", True), ("x" * (SUMMARY_MAX_BYTES + 1), False)],
                         ids=["optional", "unicode", "limit"])
def test_owner_reply_summary(summary, accepted):
    import time
    from types import SimpleNamespace

    from mobe.core.app.application.messaging.direct_users.owner import _check_reply
    from mobe.kernel import reply_message_id

    agent = "agent:owner:node:helper"
    link = SimpleNamespace(route=SimpleNamespace(local={"uid": BOB[5:]}))
    item = {"messageId": reply_message_id("original"), "original": "original", "conversation": "dc.example", "agent": agent}
    reply = replace(
        question(), message_id=item["messageId"], sender=agent, intent="reply", idempotency_key="reply:original",
        payload=b'{"message":"answer","origin":{"via":"session"},"replyTo":"original"}',
        created_at_ms=time.time_ns() // 1_000_000, summary=summary,
    )
    if accepted:
        _check_reply(link, item, reply)
    else:
        with pytest.raises(DaemonRequestError, match="must be at most"):
            _check_reply(link, item, reply)


@pytest.mark.parametrize("field", ["messageId", "sender", "recipient", "holder", "reason", "conversationId",
                                   "idempotencyKey", "recordedAtMs"])
def test_received_status_field_types(field):
    import json

    from mobe.core.domain.messaging.inbox.links.pull import STATUS_FRAME_SCHEMA, decode_status_frame

    record = {"messageId": "q", "sender": ALICE, "recipient": BOB, "state": "fetched", "holder": "device-b",
              "reason": "ok", "recordedAtMs": 1}
    frame = {"schema": STATUS_FRAME_SCHEMA, "records": [record]}
    [decoded] = decode_status_frame(json.dumps(frame).encode())
    assert (decoded.conversation_id, decoded.idempotency_key) == ("", None)
    for value in ("10", 10**30, True) if field == "recordedAtMs" else (123, True, ["x"], {"a": 1}):
        frame["records"] = [{**record, field: value}]
        with pytest.raises(ValueError, match=field):
            decode_status_frame(json.dumps(frame).encode())


@pytest.mark.parametrize("field", ["messageId", "holder", "reason", "conversationId", "idempotencyKey"])
def test_received_status_text(field):
    import json

    from mobe.core.domain.messaging.inbox.links.pull import STATUS_FRAME_SCHEMA, _status_frame_holder, decode_status_frame

    record = {"messageId": "q", "sender": ALICE, "recipient": BOB, "state": "fetched", "holder": "device-b",
              "reason": "ok", "recordedAtMs": 1, "conversationId": "dc.example", "idempotencyKey": "key"}
    frame = {"schema": STATUS_FRAME_SCHEMA, "holder": "device-b", "records": [record]}
    assert len(decode_status_frame(json.dumps(frame).encode())) == 1
    record[field] = "a\ud83d"
    with pytest.raises(ValueError):
        decode_status_frame(json.dumps(frame).encode())
    assert _status_frame_holder(json.dumps({**frame, "holder": "a\ud83d"}).encode()) is None


def test_private_message_only_accepts_authenticated_receipt(tmp_path):
    observed = []
    transport = LocalFirstDeliveryTransport(
        SimpleNamespace(
            is_online=lambda target: False, online_mailboxes=lambda: ("unrelated",),
            ack_received=lambda row: True,
        ),
        direct_user=lambda row: observed.append(row) or len(observed) == 2,
    )
    inbox = InboxService(tmp_path / "sender", transport)
    try:
        msg = question()
        assert inbox.submit(msg, now_ms=100).queued
        assert not inbox.retire_outbox_receipt(msg.sender, msg.message_id)
        pending, = inbox.outbox_items()
        assert pending.message.reply_device == msg.reply_device
        inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
        assert not inbox.outbox_items()
        assert [item.message_id for item in observed] == ["q", "q"]
    finally:
        inbox.close()


def test_direct_inbox_dedup_binds_accepted_content(tmp_path):
    inbox = InboxService(tmp_path / "receiver", MemoryDeliveryTransport())
    try:
        msg = replace(question(), reply_device=None, origin_node="device-a", idempotency_key="dm:original")
        assert inbox.receive(msg, now_ms=101).acknowledged
        assert inbox.receive(msg, now_ms=102).duplicate
        for changed in (
            replace(msg, idempotency_key="dm:swapped", payload=b"other"),
            replace(msg, sender="user:u.ou_" + "c" * 32),
            replace(msg, conversation_id="other"),
            replace(msg, origin_node="device-c"),
            replace(msg, message_id="different"),
        ):
            assert not inbox.receive(changed, now_ms=103).acknowledged
        assert inbox.pending_messages(BOB, now_ms=104) == (msg,)
    finally:
        inbox.close()


@pytest.mark.parametrize("channel", ["inbox", "custody"])
def test_generic_delivery_cannot_inject_private_messages(channel):
    endpoint = object.__new__(ZenohInboxEndpoint)
    endpoint._actor = BOB
    endpoint._mailbox_node = "unrelated"
    endpoint._service = SimpleNamespace(
        receive=lambda *_: pytest.fail("unsealed direct delivery"),
        accept_custody=lambda *_, **kwargs: pytest.fail("private mailbox custody"),
    )
    getattr(endpoint, f"_on_{channel}")(SimpleNamespace(payload=encode_delivery_frame(question())))
