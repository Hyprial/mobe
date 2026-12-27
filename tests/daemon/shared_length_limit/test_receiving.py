"""Live entry points refuse one over-long frame and log its field and size only."""

from __future__ import annotations

import json
import time
from contextlib import closing
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.app.composition.cell_delivery.peer import SelectedDeviceEndpoint
from mobe.core.domain.messaging.inbox import (
    MESSAGE_FIELDS,
    InboxService,
    MemoryDeliveryTransport,
    ZenohInboxEndpoint,
)
from mobe.core.domain.messaging.inbox.links.zenoh_link import decode_delivery_frame, encode_delivery_frame
from mobe.core.edge.adapters.transport.user_delivery.frames import decode_user_delivery, encode_user_delivery
from mobe.core.edge.adapters.transport.user_delivery.transport import ZenohUserDeliveryEndpoint
from mobe.core.runtime.ports.interface import UserDeliveryRequest
from mobe.kernel import AdmissionResult
from tests.daemon.transport.inbox.test_direct_peer import pair as pair
from tests.daemon.transport.inbox.test_user_direct import BOB, question

AGENT = "agent:owner:node:helper"
REQUEST = UserDeliveryRequest("first", "first-key", "bob", "alice/one", "body", "first-dc", "attempt")


def _normal(**changes):
    fields = {"sender": "agent:owner:other:asker", "recipient": AGENT, "reply_device": None, **changes}
    return replace(question(), **fields)


def _payload(**body: object) -> bytes:
    return json.dumps({"message": "question", **body}).encode()


def _over(field: str) -> dict[str, object]:
    long_id, long_name = "i" * 1025, "n" * 2049
    frame = {"message_id", "conversation_id", "sender", "recipient", "intent", "idempotency_key", "origin_node"}
    if field == "message_id":
        return {field: "i" * 961}
    if field in frame:
        return {field: long_id}
    bodies = {
        "replyTo": {"replyTo": long_id},
        "topic": {"topic": long_name},
        "mentions": {"mentions": [long_id]},
        "origin.provider": {"origin": {"provider": long_name}},
        "origin.sender.displayName": {"origin": {"sender": {"displayName": long_name}}},
        "origin.sender.platformId": {"origin": {"sender": {"platformId": long_id}}},
        "origin.onBehalfOf": {"origin": {"onBehalfOf": long_id}},
        "origin.platformMessageId": {"origin": {"platformMessageId": long_id}},
    }
    return {"payload": _payload(**bodies[field])}


@pytest.mark.parametrize("field", list(MESSAGE_FIELDS))
def test_an_over_long_delivery_frame_is_refused_and_logged(field, caplog) -> None:
    frame = encode_delivery_frame(_normal(**_over(field)))

    with pytest.raises(ValueError):
        decode_delivery_frame(frame)

    (line,) = [r.getMessage() for r in caplog.records if "delivery.frame_refused" in r.getMessage()]
    assert f"field={field} " in line
    assert "iiii" not in caplog.text and "nnnn" not in caplog.text


def test_a_delivery_frame_at_the_limit_is_read() -> None:
    message = _normal(message_id="é" * 480, payload=_payload(topic="é" * 1024))

    assert decode_delivery_frame(encode_delivery_frame(message)) == message


def test_a_payload_that_is_not_an_object_is_not_judged() -> None:
    for payload in (b"plain bytes", b"[1]", b"\xff"):
        message = _normal(payload=payload)
        assert decode_delivery_frame(encode_delivery_frame(message)) == message


@pytest.mark.parametrize("path", ["inbox", "custody"])
def test_only_the_over_long_frame_is_refused(tmp_path, path) -> None:
    session = SimpleNamespace(**{name: lambda *_args: SimpleNamespace(close=lambda: None)
                                 for name in ("subscribe", "declare_queryable")})
    with closing(InboxService(tmp_path / "inbox.db", MemoryDeliveryTransport())) as inbox:
        endpoint = ZenohInboxEndpoint(session, inbox, AGENT, mailbox_node="node")
        custody: list[str] = []
        inbox.accept_custody = lambda message, *, mailbox_node: custody.append(message.message_id)
        receive = getattr(endpoint, "_on_" + path)
        for message in (_normal(message_id="m-1"), _normal(message_id="long", conversation_id="c" * 1025),
                        _normal(message_id="m-2")):
            receive(SimpleNamespace(payload=encode_delivery_frame(message)))
        received = custody if path == "custody" else [m.message_id for m in inbox.pending_messages(AGENT)]
        assert received == ["m-1", "m-2"]
        endpoint.close()


def test_an_over_long_direct_message_is_refused_and_the_next_arrives(pair) -> None:
    first, second, _bus = pair
    now = time.time_ns() // 1_000_000
    normal = replace(question(), reply_device=first.routes[0].pin, created_at_ms=now)

    assert not first.dm.deliver(replace(normal, message_id="long", payload=_payload(replyTo="r" * 1025)))
    assert first.dm.deliver(normal)
    assert [m.message_id for m in second._inbox.pending_messages(BOB)] == [normal.message_id]


@pytest.mark.parametrize("field", [
    "message_id", "idempotency_key", "owner", "sender", "conversation_id", "attempt_id",
])
def test_an_over_long_user_delivery_is_refused_and_the_next_is_admitted(field, caplog) -> None:
    session, authority = Mock(), Mock()
    authority.admit.return_value = AdmissionResult.ACCEPTED
    endpoint = ZenohUserDeliveryEndpoint(session, authority, keys=Mock())

    size, limit = (961, 960) if field == "message_id" else (1025, 1024)
    for request in (replace(REQUEST, **{field: "i" * size}), REQUEST):
        endpoint._on_delivery(SimpleNamespace(payload=encode_user_delivery(request)))

    assert [call.args for call in authority.admit.call_args_list] == [(REQUEST,)]
    (line,) = [r.getMessage() for r in caplog.records if "user_delivery.frame_refused" in r.getMessage()]
    assert f"field={field} size={size} limit={limit}" in line
    assert "iiii" not in caplog.text


def test_a_user_delivery_at_the_limit_is_read() -> None:
    request = replace(REQUEST, message_id="é" * 480)

    assert decode_user_delivery(encode_user_delivery(request)) == request


def test_a_selected_device_query_over_the_limit_is_not_answered(caplog) -> None:
    service = Mock()
    service.receiver.registry.identity.authority = "bob"
    service.receiver.device = "node"
    endpoint = SelectedDeviceEndpoint(Mock(), Mock(), service)
    request = {**asdict(REQUEST), "conversation_id": "c" * 2000}

    answers = list(endpoint._answer("selector", json.dumps({"request": request, "action": "push"}).encode()))

    assert answers == []
    assert service.method_calls == []
    (line,) = [r.getMessage() for r in caplog.records if "user_delivery.frame_refused" in r.getMessage()]
    assert "field=conversation_id size=2000 limit=1024" in line
