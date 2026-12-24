"""A send or receipt poll cut off by a session replacement (#2144) confirms nothing and repeats nothing.

A timed-out put may have arrived. A direct message is therefore looked up by its
receipt; a mailbox transfer is not, because its receipt does not say which
mailbox took the message over, and no further mailbox is asked.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage, InboxService
from mobe.core.domain.messaging.inbox.actor.events import (
    DispatchIoCompleted,
    DispatchIoKind,
    DispatchIoRequested,
    DispatchItem,
    DispatchOutcomeKind,
)
from mobe.core.domain.messaging.inbox.actor.worker import DeliveryIoWorker
from mobe.core.domain.messaging.inbox.links.zenoh_link import ZenohDeliveryTransport
from mobe.kernel import AdmissionResult

MESSAGE = InboxMessage(
    message_id="first",
    conversation_id="conversation",
    sender="agent:owner:node-a:alice",
    recipient="agent:owner:node-b:bob",
    payload=b'{"message":"hello"}',
    intent="message",
    lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
    created_at_ms=0,
)


class Session:
    """Puts and polls follow a script; each entry is an exception or a list of payloads."""

    def __init__(self, *, put=None, polls=()):
        self.put_error = put
        self.polls = list(polls)
        self.puts = []
        self.asked = []

    def put(self, key, payload):
        self.puts.append(key)
        if self.put_error is not None:
            raise self.put_error

    def get(self, key, *, timeout):
        self.asked.append(key)
        answer = self.polls.pop(0) if self.polls else []
        if isinstance(answer, Exception):
            raise answer
        return [SimpleNamespace(key=key, payload=payload) for payload in answer]


def link(session, timeout=0.1):
    return ZenohDeliveryTransport(session, SimpleNamespace(), receipt_timeout=timeout)


@pytest.mark.parametrize("put", [None, TimeoutError("cut")], ids=["sent", "put-cut"])
def test_a_direct_message_is_confirmed_by_a_receipt_after_a_timeout(put):
    session = Session(put=put, polls=[TimeoutError("cut"), [], [b"ack"]])
    assert link(session, 5.0).deliver(MESSAGE) is True
    assert len(session.puts) == 1
    assert len(session.asked) == 3


def test_a_direct_message_without_a_receipt_is_not_confirmed_and_not_repeated():
    session = Session(put=TimeoutError("cut"))
    assert link(session).deliver(MESSAGE) is False
    assert len(session.puts) == 1


def test_a_poll_that_times_out_during_a_transfer_counts_as_no_receipt_yet():
    session = Session(polls=[TimeoutError("cut"), [b"ack"]])
    assert link(session, 5.0).transfer_custody("node-c", MESSAGE) is True


def test_a_transfer_whose_put_timed_out_raises_without_asking_for_a_receipt():
    session = Session(put=TimeoutError("cut"), polls=[[b"ack"]])
    with pytest.raises(TimeoutError, match="cut"):
        link(session).transfer_custody("node-c", MESSAGE)
    assert len(session.puts) == 1
    assert session.asked == []


@pytest.mark.parametrize("call", ["deliver", "transfer"])
def test_other_put_errors_still_reach_the_caller(call):
    transport = link(Session(put=RuntimeError("closed"), polls=[[b"ack"]]))
    with pytest.raises(RuntimeError, match="closed"):
        transport.deliver(MESSAGE) if call == "deliver" else transport.transfer_custody("node-c", MESSAGE)


class Mailboxes:
    """Nobody is online. A gives no receipt, the put to B is cut for the first message, C would accept."""

    def __init__(self):
        self.asked = []

    def is_online(self, _recipient):
        return False

    def online_mailboxes(self):
        return ("A", "B", "C")

    def transfer_custody(self, mailbox, message):
        self.asked.append((message.message_id, mailbox))
        if mailbox == "B" and message.message_id == "first":
            raise TimeoutError("cut")
        return mailbox == "C"


def test_a_cut_transfer_keeps_the_retry_and_asks_no_further_mailbox(tmp_path):
    transport = Mailboxes()
    service = InboxService(tmp_path / "sender.sqlite3", transport)
    result = service.submit(MESSAGE, now_ms=0)
    assert result.accepted and result.queued
    assert service.outbox_count() == 1
    assert transport.asked == [("first", "A"), ("first", "B")]


def test_a_cut_transfer_does_not_stop_the_rest_of_the_batch(actor_host):
    transport = Mailboxes()
    worker = DeliveryIoWorker(
        transport,
        lambda _request, _result: AdmissionResult.ACCEPTED,
        lambda _request, _result, _reason: True,
        actor_host=actor_host,
    )
    items = (DispatchItem(MESSAGE), DispatchItem(replace(MESSAGE, message_id="second")))
    try:
        result = worker._run(DispatchIoRequested("batch", 1, 1, DispatchIoKind.DELIVERY, items))
    finally:
        assert worker.drain(5)
    assert isinstance(result, DispatchIoCompleted), result
    assert [(row.message_id, row.kind, row.custody_mailbox) for row in result.outcomes] == [
        ("first", DispatchOutcomeKind.QUEUED, None),
        ("second", DispatchOutcomeKind.CUSTODY, "C"),
    ]
    assert transport.asked == [("first", "A"), ("first", "B"), ("second", "A"), ("second", "B"), ("second", "C")]
