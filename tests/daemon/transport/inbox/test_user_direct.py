"""Safety properties of cross-account direct delivery in the existing durable queue."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle, InboxMessage, InboxService, MemoryDeliveryTransport,
    ZenohInboxEndpoint,
)
from mobe.core.domain.messaging.inbox.links.local_link import LocalFirstDeliveryTransport
from mobe.core.domain.messaging.inbox.links.zenoh_link import encode_delivery_frame

ALICE = "user:u.ou_" + "a" * 32
BOB = "user:u.ou_" + "b" * 32


def question():
    return InboxMessage(
        message_id="q", conversation_id="dc.example", sender=ALICE, recipient=BOB,
        payload=b'{"message":"question"}', intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=100,
        reply_device="device-b",
    )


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
