"""A stored payload that is not parsed is read as opaque content.

The rows are written first and the parser changes afterwards, so these tests
cover rows that are already in the database when the content check starts.
"""

from dataclasses import replace
import json

import pytest

from mobe.core.domain.messaging.inbox import DeliveryCustodyCoordinator, DeliveryCustodyFacade, MemoryDeliveryTransport
from mobe.core.domain.messaging.inbox.authority.read import _payload_reply_to
from mobe.core.domain.messaging.inbox.batch.contract import BatchRow, classify
from mobe.core.domain.messaging.inbox.batch.snapshot import _decoded_payload
from mobe.core.domain.messaging.inbox.contracts.summary import body_bytes, body_text
from mobe.core.domain.messaging.inbox.correlation import reply_message_id
from mobe.core.domain.messaging.inbox.envelope import EnvelopeStampingTransport, split_payload, stamp_payload
from mobe.core.domain.messaging.inbox.envelope import payload as envelope_payload
from tests.daemon.inbox.authority.full_writer.support import (
    PARSED_PAYLOAD,
    _actor_host,
    _Events,
    _message,
    _wait_until,
    authority as authority,
    stop_parsing,
)

GROUP = "g.vfsyhl6pse7re5hvmjh6witzje"
ENVELOPED = PARSED_PAYLOAD[:-1] + b',"envelope":{"class":"interaction","v":1}}'


def _group_reply(message_id):
    return replace(
        _message(message_id, intent="reply"), payload=PARSED_PAYLOAD,
        sender="user:u.ou_0123456789abcdef", conversation_id=GROUP,
    )


@pytest.mark.parametrize("error", [RecursionError, ValueError])
def test_batch_snapshot_reads_an_unparsed_payload_as_opaque(authority, monkeypatch, error):
    facade, coordinator, _, _ = authority
    first = coordinator._cell.snapshot()
    rows = (_message("before"), _group_reply("stored"), _message("after"))
    for row in rows:
        assert facade.receive(row, now_ms=10).accepted
    stop_parsing(monkeypatch, PARSED_PAYLOAD, error)
    recipient = rows[0].recipient
    for _ in range(8):
        selection = facade.batch_snapshot(recipient, keys=(recipient,), now_ms=11, mark_fetched=False)
        assert {row.message.message_id for row in selection.rows} == {"before", "stored", "after"}
    assert facade.receive(_message("next"), now_ms=12).accepted
    fetched = facade.fetch_pending(recipient, now_ms=13)
    assert {row.message_id for row in fetched} == {"before", "stored", "after", "next"}
    snapshot = coordinator._cell.snapshot()
    assert (snapshot.generation, snapshot.failures_in_window) == (first.generation, first.failures_in_window)


def test_retry_reads_an_unparsed_payload_as_opaque(tmp_path, monkeypatch):
    sent = []

    class Transport(MemoryDeliveryTransport):
        online = False

        def is_online(self, recipient):
            return self.online

        def deliver(self, message):
            sent.append(message)
            return True

    transport = Transport()
    database = tmp_path / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, EnvelopeStampingTransport(transport), _Events(), actor_host=_actor_host(), node_id="node-a",
    )
    facade = DeliveryCustodyFacade(coordinator, database)
    rows = [replace(_message(name, intent="request"), payload=payload) for name, payload in (
        ("before", b'{"message":"one"}'), ("stored", PARSED_PAYLOAD), ("after", b'{"message":"two"}'))]
    try:
        generation = facade.generation
        for row in rows:
            assert facade.submit(row, now_ms=10).queued
        stop_parsing(monkeypatch, PARSED_PAYLOAD)
        transport.online = True
        assert facade.wake_outbox_recipient(rows[0].recipient, now_ms=11)
        facade.retry_due(now_ms=12)
        _wait_until(lambda: len(sent) == 3)
        payloads = {message.message_id: message.payload for message in sent}
        assert payloads["stored"] == PARSED_PAYLOAD
        assert all(b'"envelope"' in payloads[name] for name in ("before", "after"))
        assert facade.generation == generation
    finally:
        assert coordinator.drain(2).complete


@pytest.mark.parametrize("error", [RecursionError, ValueError])
def test_stored_payload_readers_use_their_opaque_result(monkeypatch, error):
    stop_parsing(monkeypatch, PARSED_PAYLOAD, error)
    message = _group_reply("stored")
    text = PARSED_PAYLOAD.decode()
    assert (body_text(message), body_bytes(message)) == (text, len(text))
    assert _payload_reply_to(PARSED_PAYLOAD) is None
    assert _decoded_payload(PARSED_PAYLOAD) == {}
    row = BatchRow("inbox", message, 1, text, len(text))
    assert classify(row) == classify(replace(row, message=replace(message, payload=b"plain text")))
    request = replace(message, intent="request")
    assert stamp_payload(request) is request


def test_payload_envelope_stays_in_a_payload_that_is_not_parsed(monkeypatch):
    assert split_payload(ENVELOPED)[1] is not None
    stop_parsing(monkeypatch, ENVELOPED)
    assert split_payload(ENVELOPED) == (ENVELOPED, None)


@pytest.mark.parametrize("step", ["encode", "compare"])
def test_payload_envelope_stays_when_it_is_not_compared(monkeypatch, step):
    class Value(dict):
        def __ne__(self, other):
            raise RecursionError("sample payload")

    loads = json.loads
    if step == "encode":
        def encode(value):
            raise RecursionError("sample payload")
        monkeypatch.setattr(envelope_payload, "_canonical", encode)
    else:
        monkeypatch.setattr(json, "loads", lambda raw: loads(raw) if raw == ENVELOPED else Value(loads(raw)))
    assert split_payload(ENVELOPED) == (ENVELOPED, None)


def test_correlated_reply_ignores_a_stored_payload(authority, monkeypatch):
    facade, _, _, _ = authority
    payload = json.dumps({"message": "answer", "replyTo": "question"}).encode()
    reply = replace(
        _message(reply_message_id("question"), intent="reply"), payload=payload, idempotency_key="reply:question",
    )
    assert facade.receive(reply, now_ms=10).accepted
    selectors = {"sender": reply.sender, "recipient": reply.recipient,
                 "conversation_id": reply.conversation_id, "request_message_id": "question"}
    assert facade.correlated_reply(**selectors) is not None
    stop_parsing(monkeypatch, payload)
    assert facade.correlated_reply(**selectors) is None
