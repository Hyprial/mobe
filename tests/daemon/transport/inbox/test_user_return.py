"""Only the requesting device can commit the exact return into the bound user's history.

Decision record (S6 slice A3, 2026-12-22):
- ``test_user_return_uses_device_transport_and_committed_receipt`` runs on
  python, rust, and both mixed python/rust directions through
  ``open_transport_session``.
- ``test_retry_confirms_user_return_only_on_the_requesting_device`` runs on
  both python and rust through ``open_transport_session``.
- The memory-transport and fake-session unit tests never open a real session
  and remain unchanged.
"""

from contextlib import ExitStack
from dataclasses import replace
from queue import Queue
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle, DeliveryStatusEndpoint, InboxMessage, InboxService, MemoryDeliveryTransport,
    ZenohDeliveryTransport, ZenohInboxEndpoint,
)
from mobe.core.domain.messaging.inbox.links.zenoh_link import encode_delivery_frame
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.kernel import canonical_agent_uri, canonical_user_uri, reply_message_id
from tests.daemon.transport.inbox.test_zenoh_inbox_integration import (
    _Presence, _RecordingSession, _actor_owned_sender,
)
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


UID = "u.ou_" + "a" * 32
HERE = "d." + "a" * 32
THERE = "d." + "b" * 32
ASKER = canonical_user_uri(UID)
AGENT = canonical_agent_uri("remote", THERE, "helper")


def question():
    return InboxMessage(
        message_id="original", conversation_id="dialog", sender=ASKER, recipient=AGENT,
        payload=b'{"message":"ready?"}', intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=time.time_ns() // 1_000_000,
    )


def answer():
    return replace(
        question(), sender=AGENT, recipient=ASKER, message_id=reply_message_id("original"),
        intent="reply", idempotency_key="reply:original",
        payload=b'{"replyTo":"original","message":"ready"}', origin_node=THERE,
    )


class _ReadinessEndpoint(ZenohInboxEndpoint):
    """Check the actual subscription and receipt route with a disposable key."""

    def __init__(self, session, service, actor, *, receipt_sender, **kwargs):
        probe_id = f"readiness-{uuid4().hex}"
        keys = KeySpace()
        self._probe_inbox = keys.inbox(actor, probe_id)
        self._probe_receipt = keys.receipt(receipt_sender, probe_id)
        self._probe_seen = threading.Event()
        super().__init__(session, service, actor, **kwargs)

    def _on_inbox(self, sample):
        if str(sample.key) == self._probe_inbox and sample.payload == b"readiness":
            self._probe_seen.set()
            return
        super()._on_inbox(sample)

    def _receipt(self, selector):
        if selector == self._probe_receipt:
            return b"ready" if self._probe_seen.is_set() else None
        return super()._receipt(selector)

    def wait_for_route_from(self, sender):
        deadline = time.monotonic() + 10
        while (remaining := deadline - time.monotonic()) > 0:
            sender.put(self._probe_inbox, b"readiness")
            if self._probe_seen.wait(min(0.1, remaining)) and any(
                sample.payload == b"ready"
                for sample in sender.get(self._probe_receipt, timeout=min(0.2, remaining))
            ):
                return
            if self._probe_seen.is_set():
                time.sleep(min(0.01, remaining))
        pytest.fail(f"inbox and receipt route did not become ready for {self._actor}")


@pytest.fixture(
    params=[("python", "python"), ("rust", "rust"), ("python", "rust"), ("rust", "python")],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def return_endpoints(request, tmp_path):
    left_impl, right_impl = request.param
    endpoint = free_endpoint()
    with ExitStack() as cleanup:
        left = open_transport_session(left_impl, listen=(endpoint,))
        cleanup.callback(left.close)
        right = open_transport_session(right_impl, connect=(endpoint,))
        cleanup.callback(right.close)
        wait_pair_connected(left, right)
        requester = _actor_owned_sender(
            tmp_path / "ask.db", ZenohDeliveryTransport(left, _Presence(AGENT), origin_node=HERE),
        )
        cleanup.callback(requester.close)
        respondent = InboxService(
            tmp_path / "answer.db",
            ZenohDeliveryTransport(right, _Presence(HERE), origin_node=THERE, receipt_timeout=2),
            node_id=THERE,
        )
        cleanup.callback(respondent.close)
        agent = _ReadinessEndpoint(right, respondent, AGENT, receipt_sender=ASKER)
        cleanup.callback(agent.close)
        user = _ReadinessEndpoint(left, requester, HERE, receipt_sender=AGENT, bound_uid=lambda: UID)
        cleanup.callback(user.close)
        agent.wait_for_route_from(left)
        user.wait_for_route_from(right)
        yield requester, respondent


def test_user_return_uses_device_transport_and_committed_receipt(return_endpoints):
    requester, respondent = return_endpoints
    assert not requester.submit(question()).queued
    original, = respondent.pending_messages(AGENT)
    assert original.origin_node == HERE
    reply = replace(answer(), reply_device=original.origin_node, origin_node=None)
    assert not respondent.submit(reply).queued
    assert not respondent.outbox_count()
    received, = requester.pending_messages(ASKER)
    assert received == replace(reply, reply_device=None, origin_node=THERE)
    assert not requester.pending_messages(HERE)


def test_late_request_commit_is_queued_and_retry_deduplicates(return_endpoints, monkeypatch):
    requester, respondent = return_endpoints
    receive = respondent.receive
    entered = threading.Event()
    release = threading.Event()
    deliveries = Queue()

    def receive_after_release(message):
        entered.set()
        assert release.wait(15), "test did not release the inbox commit"
        result = receive(message)
        deliveries.put(result)
        return result

    monkeypatch.setattr(respondent, "receive", receive_after_release)
    original = question()
    try:
        submitted = requester.submit(original)
        assert submitted.accepted and submitted.queued
        assert entered.wait(10), "the original did not reach the recipient"
        assert not respondent.has_received(original.message_id)
        queued, = requester.outbox_items()
        assert queued.message == original
    finally:
        release.set()

    committed = deliveries.get(timeout=10)
    assert committed.acknowledged and not committed.duplicate
    retried, = requester.retry_due(now_ms=queued.next_attempt_ms)
    assert retried.accepted and not retried.queued
    assert not requester.outbox_count()
    duplicate = deliveries.get(timeout=10)
    assert duplicate.acknowledged and duplicate.duplicate
    assert respondent.pending_messages(AGENT) == (replace(original, origin_node=HERE),)


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_retry_confirms_user_return_only_on_the_requesting_device(tmp_path, impl: str):
    endpoint = free_endpoint()
    left = open_transport_session(impl, listen=(endpoint,))
    try:
        right = open_transport_session(impl, connect=(endpoint,))
    except BaseException:
        left.close()
        raise
    wait_pair_connected(left, right)
    receiver = InboxService(tmp_path / "recv.db", MemoryDeliveryTransport(), node_id=HERE)
    status = DeliveryStatusEndpoint(left, receiver.delivery_status, holder=HERE)
    transport = ZenohDeliveryTransport(right, _Presence(HERE), origin_node=THERE)
    reply = replace(answer(), reply_device=HERE)
    try:
        time.sleep(0.5)
        receiver.submit(question(), defer_direct=True)
        assert not transport.ack_received(reply)
        assert receiver.receive(answer(), require_original=True).acknowledged
        assert not transport.ack_received(replace(reply, reply_device=THERE))
        assert not transport.ack_received(replace(reply, reply_device=None))
        assert not transport.ack_received(replace(reply, recipient=canonical_user_uri("u.ou_" + "b" * 32)))
        assert transport.ack_received(reply)
    finally:
        status.close()
        receiver.close()
        right.close()
        left.close()


def test_restarted_reply_waits_for_the_original_device_not_a_mailbox(tmp_path):
    db = tmp_path / "reply.db"
    transport = MemoryDeliveryTransport()
    transport.advertise_mailbox("relay")
    reply = replace(answer(), reply_device=HERE, origin_node=None)
    transport.confirm_custody(reply.message_id)
    transport.confirm_direct(reply.message_id)
    transport.set_online(ASKER, True)
    service = InboxService(db, transport, node_id=THERE)
    try:
        held = service.submit(reply, now_ms=100)
        assert held.queued
        assert not transport.delivered
        assert not transport.custody_transfers
    finally:
        service.close()
    service = InboxService(db, transport, node_id=THERE)
    try:
        item, = service.outbox_items()
        assert item.message.reply_device == HERE
        assert item.message.recipient == ASKER
        transport.set_online(HERE, True)
        assert service.wake_outbox_recipient(HERE, now_ms=110)
        service.retry_due(now_ms=111)
        assert transport.delivered == [reply.message_id]
        assert not service.outbox_count()
    finally:
        service.close()


@pytest.mark.parametrize("change", [
    {"sender": canonical_agent_uri("remote", THERE, "third")},
    {"recipient": canonical_user_uri("u.ou_" + "e" * 32)},
    {"message_id": "unrelated"}, {"intent": "inform"},
    {"origin_node": HERE}, {"origin_node": None},
    {"conversation_id": "another"}, {"idempotency_key": "reply:other"},
    {"payload": b'{"replyTo":"other"}'},
    {"payload": b'{"replyTo":"other","replyTo":"original"}'},
    {"payload": b'[]'}, {"payload": b'bad-json'},
])
def test_other_messages_cannot_use_node_route_or_poison_dedup(tmp_path, change):
    service = InboxService(tmp_path / "in.db", MemoryDeliveryTransport(), node_id=HERE)
    binding = [UID]
    endpoint = ZenohInboxEndpoint(_RecordingSession(), service, HERE, bound_uid=lambda: binding[0])

    def put(message):
        endpoint._on_inbox(SimpleNamespace(payload=encode_delivery_frame(message)))

    try:
        put(answer())
        assert not service.has_received(answer().message_id)
        service.submit(question(), defer_direct=True)
        put(replace(answer(), **change))
        assert not service.pending_all()
        binding[0] = None
        put(answer())
        assert not service.has_received(answer().message_id)
        binding[0] = UID
        put(answer())
        put(answer())
        answer_for_row, = service.pending_messages(ASKER)
        assert answer_for_row.message_id == answer().message_id
    finally:
        endpoint.close()
        service.close()
