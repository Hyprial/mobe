"""History and reply return between an owner's devices go on past one over-long item."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace

import pytest

from mobe.core.app.application.messaging.direct_users import owner, owner_history
from mobe.core.domain.messaging.inbox import InboxService
from tests.daemon.transport.owner.test_history_exchange import devices as devices
from tests.daemon.transport.owner.test_history_records import doc, entry, record
from tests.daemon.transport.owner.test_return import homes as homes
from tests.daemon.transport.owner.test_return import original
from tests.daemon.transport.inbox.test_user_return import ASKER


def _long(position: int, field: str):
    item = entry(position)
    if field == "messageId":
        return replace(item, message_id="é" * 600)
    body = json.dumps({"message": "original", "topic": "t" * 2049, "origin": {"via": "session"}}).encode()
    return replace(item, body=body, payload_sha256=hashlib.sha256(body).hexdigest())


def _logs(app) -> list[tuple[str, dict]]:
    logged: list[tuple[str, dict]] = []
    app._log = lambda level, source, event, **fields: logged.append((event, fields))
    return logged


def _skipped(logged) -> list[tuple[str, str]]:
    return [(f["side"], f["field"]) for event, f in logged if event == "history.item_skipped"]


@pytest.mark.parametrize("field", ["messageId", "topic"])
def test_history_passes_an_over_long_item_and_does_not_return_to_it(devices, field) -> None:
    a, b, bus = devices
    logged = _logs(a)
    record(a.home, entry(1))
    record(a.home, _long(2, field))
    record(a.home, entry(3))

    a.exchange.sync()

    assert sorted(doc(b.home)) == ["sample-1", "sample-3"]
    assert _skipped(logged) == [("not_sent", field)]
    frames = len(bus.frames)
    assert frames == 4
    a.exchange.close()
    a.exchange = owner.OwnerExchange(a.dm)
    a.exchange.sync()
    assert len(bus.frames) == frames
    assert len(_skipped(logged)) == 1


def test_an_over_long_item_that_arrives_is_not_stored_and_is_answered_once(devices, monkeypatch) -> None:
    a, b, bus = devices
    logged = _logs(b)
    check = getattr(owner_history, "_overlong", lambda body: None)
    sender_side = []

    def only_on_receipt(body):
        sender_side.append(body)
        return check(body) if len(sender_side) % 2 == 0 else None

    monkeypatch.setattr(owner_history, "_overlong", only_on_receipt, raising=False)
    record(a.home, _long(1, "topic"))

    a.exchange.sync()

    assert not b.home.commits
    assert _skipped(logged) == [("received", "topic")]
    frames = len(bus.frames)
    record(a.home, entry(2))
    monkeypatch.setattr(owner_history, "_overlong", check, raising=False)
    a.exchange.sync()
    assert len(bus.frames) == frames + 2
    assert sorted(doc(b.home)) == ["sample-2"]


def test_a_refused_reply_does_not_hold_back_the_next_one(homes, monkeypatch) -> None:
    """Pins existing behaviour of the owner return: it needs no change for this to hold.

    The over-long reply stands for a row stored before the limit, so the check
    on new messages is off while it is written.
    """

    a, b, _ = homes
    with monkeypatch.context() as patch:
        patch.setattr(InboxService, "_overlong_refusal", lambda self, message: None)
        refused = original(a, b, label="o" * 1100)
    following = original(a, b, label="following")

    a.exchange.sync()

    received = [message.message_id for message in b._inbox.pending_messages(ASKER)]
    assert following.message_id in received
    assert refused.message_id not in received
    later = original(a, b, label="later")
    a.exchange.sync()
    received = [message.message_id for message in b._inbox.pending_messages(ASKER)]
    assert later.message_id in received and refused.message_id not in received


@pytest.mark.parametrize(("field", "size"), [
    ("agent", 1025), ("user", 1025), ("from", 1025), ("to", 1025), ("messageId", 961),
    ("conversationId", 1025), ("intent", 1025), ("replyTo", 1025), ("topic", 2049),
])
def test_each_field_of_a_history_item_is_checked(field: str, size: int) -> None:
    payload = {field: "v" * size} if field in ("replyTo", "topic") else {}
    body = {"body": base64.b64encode(json.dumps(payload).encode()).decode()}
    if not payload:
        body[field] = "v" * size

    found = owner_history._overlong(body)

    assert found is not None and (found.field, found.size) == (field, size)
