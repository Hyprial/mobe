"""The inbox tells its owner about each new message, once.

Messages arrive at time 1, so they are read at time 1 too: by today's clock their hold time is long over.
"""

from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle, InboxMessage, InboxService, MemoryDeliveryTransport,
)

WORKER = "agent:op:node-a:worker"


def _message(message_id, intent):
    return InboxMessage(
        message_id=message_id, conversation_id="conversation-1", sender="agent:op:node-a:requester",
        recipient=WORKER, payload=b"{}", intent=intent, lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=0,
    )


def test_each_new_message_is_told_once(tmp_path):
    told = []
    inbox = InboxService(tmp_path / "inbox.sqlite3", MemoryDeliveryTransport(), node_id="node-a",
                         on_received=told.append)
    try:
        accepted = [inbox.receive(message, now_ms=1).accepted for message in (
            _message("one", "request"), _message("one", "request"), _message("two", "reply"))]
        assert [message.message_id for message in inbox.pending_messages(WORKER, now_ms=1)] == ["one", "two"]
    finally:
        inbox.close()
    assert accepted == [True, False, True] and told == [WORKER, WORKER]
