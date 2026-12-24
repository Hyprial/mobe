"""Durable inbox integration tests over real loopback transport sessions.

Decision record (S6 slice A3, 2026-12-22):
- All 11 live two-session integration tests run on both python and rust through
  ``open_transport_session``.
- ``test_two_sessions_deliver_only_after_receiver_durable_receipt`` also covers
  mixed python/rust pairs in both directions.
- ``ZenohProgressSubscriptionDeclarationTests`` exercises ``_RecordingSession``
  without opening a real transport session and remains unchanged.
"""

from __future__ import annotations

import json
import logging
import socket
import tempfile
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    DeliveryStatusEndpoint,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    RetryPolicy,
    ZenohDeliveryTransport,
    ZenohInboxEndpoint,
    publish_fetch_receipt,
)
from mobe.core.domain.messaging.inbox.links import zenoh_link
from mobe.core.domain.messaging.inbox.tracking.progress import ProgressEvent, encode_progress_event
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from tests.support.actor_hosts import new_actor_host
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


@contextmanager
def _connected_pair(
    listen_impl: str, connect_impl: str | None = None
) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority]]:
    dial_impl = listen_impl if connect_impl is None else connect_impl
    endpoint = free_endpoint()
    listener = open_transport_session(listen_impl, listen=(endpoint,))
    try:
        connector = open_transport_session(dial_impl, connect=(endpoint,))
    except BaseException:
        listener.close()
        raise
    try:
        wait_pair_connected(listener, connector)
        yield listener, connector
    finally:
        connector.close()
        listener.close()


class _Presence:
    def __init__(self, actor: str, mailbox: str | None = None) -> None:
        self.actor = actor
        self.mailbox = mailbox

    def actor_online(self, actor: str) -> bool:
        return actor == self.actor

    def online_mailboxes(self) -> tuple[str, ...]:
        return (self.mailbox,) if self.mailbox else ()


class _DiscardInboxEvents:
    def publish(self, _event: object) -> None:
        pass


class _CountingZenohDeliveryTransport(ZenohDeliveryTransport):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.delivery_attempts = 0

    def deliver(self, message: InboxMessage) -> bool:
        self.delivery_attempts += 1
        return super().deliver(message)


def _actor_owned_sender(
    database: Path,
    transport: ZenohDeliveryTransport,
) -> DeliveryCustodyFacade:
    coordinator = DeliveryCustodyCoordinator(
        database,
        transport,
        _DiscardInboxEvents(),
        retry_policy=RetryPolicy(),
        node_id="mac", actor_host=new_actor_host(),
    )
    return DeliveryCustodyFacade(coordinator, database)


def _port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _progress_message() -> InboxMessage:
    event = ProgressEvent(
        delivery_id="delivery-9",
        conversation_id="conversation-9",
        actor="agent:bob:pc:worker",
        harness="pi",
        phase="tool-call",
        seq=0,
        emitted_at_ms=1_000,
        summary="running read",
    )
    return InboxMessage(
        message_id="progress:delivery-9:0",
        conversation_id="conversation-9",
        sender="agent:bob:pc:worker",
        recipient="agent:alice:mac:sender",
        payload=encode_progress_event(event),
        intent="progress",
        lifecycle=DeliveryLifecycle.ONLINE_ONLY,
        created_at_ms=1_000,
    )


def _wait(predicate, timeout: float = 3.0) -> bool:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_ack_received_status_settles_restarted_sender_idempotently(
    impl: str,
) -> None:
    """A durable recipient ACK retires the sender row after restart."""

    with _connected_pair(impl) as (receiver_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actor = "agent:bob:pc:homepage-typewriter"
            receiver = InboxService(
                root / "receiver.sqlite3",
                MemoryDeliveryTransport(),
                node_id="pc",
            )
            status_endpoint = DeliveryStatusEndpoint(
                receiver_transport,
                receiver.delivery_status,
                holder="pc",
            )
            database = root / "sender.sqlite3"
            first_transport = _CountingZenohDeliveryTransport(
                sender_transport,
                _Presence(actor),
                receipt_timeout=0.25,
                origin_node="mac",
            )
            sender = _actor_owned_sender(database, first_transport)
            message = InboxMessage(
                message_id="msg-lost-ack-restart",
                conversation_id="conversation-fresh-from-send",
                sender="agent:alice:mac:introducer",
                recipient=actor,
                payload=b"committed despite lost ack",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=time.time_ns() // 1_000_000,
            )
            try:
                time.sleep(0.5)
                submitted = sender.submit(message, now_ms=message.created_at_ms)
                assert submitted.accepted
                assert submitted.queued
                assert first_transport.delivery_attempts == 1
                assert sender.outbox_item(message.message_id).attempts == 1

                receiver.receive(message, now_ms=message.created_at_ms + 1)
                (committed,) = receiver.delivery_status_records(
                    message.sender, message_id=message.message_id
                )
                assert committed.reason == "ACK_RECEIVED"
                assert committed.holder == "pc"

                due_ms = sender.outbox_item(message.message_id).next_attempt_ms
                sender.close()
                restarted_transport = _CountingZenohDeliveryTransport(
                    sender_transport,
                    _Presence(actor),
                    receipt_timeout=0.25,
                    origin_node="mac",
                )
                sender = _actor_owned_sender(database, restarted_transport)

                [settled] = sender.retry_due(now_ms=due_ms)

                assert settled.accepted
                assert not settled.queued
                assert restarted_transport.delivery_attempts == 0
                assert sender.outbox_count() == 0
                assert sender.dlq_count() == 0

                assert sender.retry_due(now_ms=due_ms + 1) == []
                assert restarted_transport.delivery_attempts == 0
                assert sender.outbox_count() == 0
            finally:
                sender.close()
                status_endpoint.close()
                receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_ack_status_requires_recipient_holder_case_insensitively(
    impl: str,
) -> None:
    with _connected_pair(impl) as (receiver_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actor = "agent:bob:pc:homepage-typewriter"
            wrong_receiver = InboxService(
                root / "wrong-receiver.sqlite3",
                MemoryDeliveryTransport(),
                node_id="other-node",
            )
            wrong_status = DeliveryStatusEndpoint(
                receiver_transport,
                wrong_receiver.delivery_status,
                holder="other-node",
            )
            delivery = _CountingZenohDeliveryTransport(
                sender_transport,
                _Presence(actor),
                receipt_timeout=0.25,
                origin_node="mac",
            )
            sender = _actor_owned_sender(root / "sender.sqlite3", delivery)
            message = InboxMessage(
                message_id="msg-wrong-ack-holder",
                conversation_id="conversation-wrong-ack-holder",
                sender="agent:alice:mac:introducer",
                recipient=actor,
                payload=b"do not retire from another holder",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=time.time_ns() // 1_000_000,
            )
            matching_receiver = None
            matching_status = None
            try:
                time.sleep(0.5)
                assert sender.submit(message, now_ms=message.created_at_ms).queued
                wrong_receiver.receive(message, now_ms=message.created_at_ms + 1)

                assert not delivery.ack_received(message)
                assert sender.outbox_count() == 1
                due_ms = sender.outbox_item(message.message_id).next_attempt_ms
                [retried] = sender.retry_due(now_ms=due_ms)

                assert retried.queued
                assert sender.outbox_count() == 1
                assert sender.outbox_item(message.message_id).attempts == 2
                assert delivery.delivery_attempts == 2

                matching_receiver = InboxService(
                    root / "matching-receiver.sqlite3",
                    MemoryDeliveryTransport(),
                    node_id="PC",
                )
                matching_status = DeliveryStatusEndpoint(
                    receiver_transport,
                    matching_receiver.delivery_status,
                    holder="PC",
                )
                matching_receiver.receive(message, now_ms=message.created_at_ms + 2)
                assert delivery.ack_received(message)
            finally:
                if matching_status is not None:
                    matching_status.close()
                if matching_receiver is not None:
                    matching_receiver.close()
                sender.close()
                wrong_status.close()
                wrong_receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_absent_ack_status_keeps_retrying_and_increments_attempts(
    impl: str,
) -> None:
    """A retry continues until the recipient later reports its durable ACK."""

    with _connected_pair(impl) as (receiver_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actor = "agent:bob:pc:homepage-typewriter"
            receiver = InboxService(
                root / "receiver.sqlite3",
                MemoryDeliveryTransport(),
                node_id="pc",
            )
            status_endpoint = DeliveryStatusEndpoint(
                receiver_transport,
                receiver.delivery_status,
                holder="pc",
            )
            delivery = _CountingZenohDeliveryTransport(
                sender_transport,
                _Presence(actor),
                receipt_timeout=0.25,
                origin_node="mac",
            )
            sender = _actor_owned_sender(root / "sender.sqlite3", delivery)
            message = InboxMessage(
                message_id="msg-no-durable-ack",
                conversation_id="conversation-no-durable-ack",
                sender="agent:alice:mac:introducer",
                recipient=actor,
                payload=b"still needs delivery",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=time.time_ns() // 1_000_000,
            )
            try:
                time.sleep(0.5)
                submitted = sender.submit(message, now_ms=message.created_at_ms)
                assert submitted.queued
                assert delivery.delivery_attempts == 1
                assert sender.outbox_item(message.message_id).attempts == 1
                initial_status = receiver.delivery_status_records(
                    message.sender, message_id=message.message_id
                )
                assert not any(
                    record.reason == "ACK_RECEIVED" for record in initial_status
                )

                due_ms = sender.outbox_item(message.message_id).next_attempt_ms
                [retried] = sender.retry_due(now_ms=due_ms)

                assert retried.accepted
                assert retried.queued
                assert delivery.delivery_attempts == 2
                retried_item = sender.outbox_item(message.message_id)
                assert retried_item is not None
                assert retried_item.attempts == 2
                assert sender.outbox_count() == 1
                assert sender.dlq_count() == 0

                receiver.receive(message, now_ms=due_ms + 1)
                (committed,) = receiver.delivery_status_records(
                    message.sender, message_id=message.message_id
                )
                assert committed.reason == "ACK_RECEIVED"

                next_due_ms = retried_item.next_attempt_ms
                [settled] = sender.retry_due(now_ms=next_due_ms)

                assert not settled.queued
                assert delivery.delivery_attempts == 2
                assert sender.outbox_count() == 0
                assert sender.dlq_count() == 0

                assert sender.retry_due(now_ms=next_due_ms + 1) == []
                assert delivery.delivery_attempts == 2
            finally:
                sender.close()
                status_endpoint.close()
                receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_genuinely_undelivered_message_still_exhausts_and_alarms(
    impl: str,
) -> None:
    with _connected_pair(impl) as (receiver_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receiver = InboxService(
                root / "receiver.sqlite3",
                MemoryDeliveryTransport(),
                node_id="pc",
            )
            status_endpoint = DeliveryStatusEndpoint(
                receiver_transport,
                receiver.delivery_status,
                holder="pc",
            )
            sender = _actor_owned_sender(
                root / "sender.sqlite3",
                ZenohDeliveryTransport(
                    sender_transport,
                    _Presence("different-actor"),
                    receipt_timeout=0.25,
                    origin_node="mac",
                ),
            )
            sent_at_ms = time.time_ns() // 1_000_000
            message = InboxMessage(
                message_id="msg-genuinely-undelivered",
                conversation_id="conversation-no-recipient",
                sender="agent:alice:mac:introducer",
                recipient="agent:bob:pc:missing",
                payload=b"nobody committed this",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=sent_at_ms,
            )
            try:
                time.sleep(0.5)
                assert sender.submit(message, now_ms=sent_at_ms).queued

                sender.retry_due(
                    now_ms=sender.outbox_item(message.message_id).expires_at_ms
                )

                assert sender.outbox_count() == 0
                assert sender.dlq_count() == 1
                (failed,) = sender.delivery_status_records(
                    message.sender, message_id=message.message_id
                )
                assert failed.state.value == "expired"
                assert failed.reason == "TTL_EXPIRED"
                deadline = time.monotonic() + 3.0
                notices = sender.system_notices(message.sender)
                while not notices and time.monotonic() < deadline:
                    time.sleep(0.02)
                    notices = sender.system_notices(message.sender)
                (alarm,) = notices
                assert b"TTL_EXPIRED" in alarm.payload
            finally:
                sender.close()
                status_endpoint.close()
                receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_remote_terminal_failure_reaches_sender_daemon_without_receipt(
    impl: str,
) -> None:
    with _connected_pair(impl) as (sender_transport, holder_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sender = InboxService(
                root / "sender.sqlite3",
                MemoryDeliveryTransport(),
                node_id="mac",
            )
            sender_endpoint = ZenohInboxEndpoint(
                sender_transport,
                sender,
                "mac",
                notice_node="mac",
            )
            holder = InboxService(
                root / "holder.sqlite3",
                ZenohDeliveryTransport(holder_transport, _Presence("mac")),
                node_id="pc",
            )
            message = InboxMessage(
                message_id="msg-remote-failure",
                conversation_id="dm:alice:bob",
                sender="agent:alice:mac:sender",
                recipient="agent:bob:pc:worker",
                payload=b"opaque-proto-frame",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=0,
            )
            try:
                time.sleep(0.5)
                holder.receive(message, now_ms=1)
                holder.fail(
                    message.recipient,
                    message.message_id,
                    "PROVIDER_BLOCKED",
                )

                deadline = time.monotonic() + 3.0
                while not sender.system_notices(message.sender):
                    if time.monotonic() >= deadline:
                        pytest.fail("remote system notice did not reach sender daemon")
                    time.sleep(0.05)
                (notice,) = sender.system_notices(message.sender)
                assert notice.intent == "system"
                assert message.message_id.encode() in notice.payload
                assert b"PROVIDER_BLOCKED" in notice.payload
                assert sender.pending_count(message.sender) == 0
                assert not sender.is_acknowledged(notice.message_id)
            finally:
                holder.close()
                sender_endpoint.close()
                sender.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_cross_node_fetch_receipt_retires_offline_sender_outbox(
    impl: str,
) -> None:
    with _connected_pair(impl) as (receiver_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actor = "agent:bob:pc:interactive"
            receiver = InboxService(
                root / "receiver.sqlite3", MemoryDeliveryTransport(), node_id="pc"
            )
            receiver_endpoint = ZenohInboxEndpoint(receiver_transport, receiver, actor)
            sender = InboxService(
                root / "sender.sqlite3",
                ZenohDeliveryTransport(
                    sender_transport,
                    _Presence("different-actor"),
                    receipt_timeout=0.25,
                ),
                node_id="mac",
            )
            sender_receipts = ZenohInboxEndpoint(
                sender_transport,
                sender,
                "mac",
                consume_fetch_receipts=True,
            )
            message = InboxMessage(
                message_id="msg-cross-node-fetch",
                conversation_id="dm:alice:bob",
                sender="agent:alice:mac:sender",
                recipient=actor,
                payload=b"pull me",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=0,
            )
            try:
                time.sleep(0.5)
                assert sender.submit(message, now_ms=0).queued
                receiver.receive(message, now_ms=1)

                sender.retry_due(now_ms=1_000)
                assert sender.outbox_count() == 1
                assert not receiver.has_fetched(message.message_id)

                assert receiver.fetch_pending(actor, now_ms=1_500) == (message,)
                publish_fetch_receipt(receiver_transport, message)
                deadline = time.monotonic() + 2.0
                while sender.outbox_count():
                    if time.monotonic() >= deadline:
                        pytest.fail("fetch receipt did not retire remote sender outbox")
                    time.sleep(0.02)

                assert receiver.has_fetched(message.message_id)
                assert sender.outbox_count() == 0
                assert sender.dlq_count() == 0
                assert (
                    sender.delivery_status_records(message.sender)[0].reason
                    == "ACK_RECEIVED"
                )
            finally:
                sender_receipts.close()
                sender.close()
                receiver_endpoint.close()
                receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_missed_fetch_push_reaches_sender_ttl_without_second_query(
    impl: str,
) -> None:
    with _connected_pair(impl) as (receiver_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actor = "agent:bob:pc:interactive"
            receiver = InboxService(
                root / "receiver.sqlite3", MemoryDeliveryTransport(), node_id="pc"
            )
            receiver_endpoint = ZenohInboxEndpoint(receiver_transport, receiver, actor)
            sender = InboxService(
                root / "sender.sqlite3",
                ZenohDeliveryTransport(
                    sender_transport,
                    _Presence("different-actor"),
                    receipt_timeout=0.25,
                ),
                node_id="mac",
            )
            message = InboxMessage(
                message_id="msg-missed-fetch-push",
                conversation_id="dm:alice:bob",
                sender="agent:alice:mac:sender",
                recipient=actor,
                payload=b"pull me after sender disconnect",
                intent="request",
                lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                created_at_ms=0,
            )
            try:
                time.sleep(0.5)
                assert sender.submit(message, now_ms=0).queued
                receiver.receive(message, now_ms=1)
                receiver.fetch_pending(actor, now_ms=2)

                sender.retry_due(now_ms=sender.durable_ttl_ms)

                assert sender.outbox_count() == 0
                assert sender.dlq_count() == 1
                (expired,) = sender.delivery_status_records(
                    message.sender, message_id=message.message_id
                )
                assert expired.reason == "TTL_EXPIRED"
            finally:
                sender.close()
                receiver_endpoint.close()
                receiver.close()


@pytest.mark.parametrize(
    ("receiver_impl", "sender_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_two_sessions_deliver_only_after_receiver_durable_receipt(
    receiver_impl: str, sender_impl: str
) -> None:
    with _connected_pair(receiver_impl, sender_impl) as (
        receiver_transport,
        sender_transport,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receiver = InboxService(
                root / "receiver.sqlite3", MemoryDeliveryTransport()
            )
            endpoint_service = ZenohInboxEndpoint(
                receiver_transport, receiver, "agent:bob:pc:worker"
            )
            sender = InboxService(
                root / "sender.sqlite3",
                ZenohDeliveryTransport(
                    sender_transport,
                    _Presence("agent:bob:pc:worker"),
                    receipt_timeout=2.0,
                ),
            )
            try:
                time.sleep(0.5)
                message = InboxMessage(
                    message_id="msg-live-zenoh",
                    conversation_id="dm:alice:bob",
                    sender="agent:alice:mac:sender",
                    recipient="agent:bob:pc:worker",
                    payload=b"opaque-proto-frame",
                    intent="request",
                    lifecycle=DeliveryLifecycle.ONLINE_ONLY,
                    created_at_ms=0,
                )
                result = sender.submit(message, now_ms=0)
                assert result.accepted
                assert not result.queued
                assert sender.outbox_count() == 0
                assert receiver.next(message.recipient) == message
            finally:
                sender.close()
                endpoint_service.close()
                receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_mailbox_custody_receipt_is_signed_after_persistence(
    impl: str,
) -> None:
    with _connected_pair(impl) as (mailbox_transport, sender_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mailbox = InboxService(root / "mailbox.sqlite3", MemoryDeliveryTransport())
            mailbox_endpoint = ZenohInboxEndpoint(
                mailbox_transport,
                mailbox,
                "agent:mailbox:local:daemon",
                mailbox_node="node-mailbox",
            )
            sender = InboxService(
                root / "sender.sqlite3",
                ZenohDeliveryTransport(
                    sender_transport,
                    _Presence("offline-recipient", mailbox="node-mailbox"),
                    receipt_timeout=2.0,
                ),
            )
            try:
                time.sleep(0.5)
                message = InboxMessage(
                    message_id="msg-live-custody",
                    conversation_id="dm:alice:bob",
                    sender="agent:alice:mac:sender",
                    recipient="agent:bob:pc:worker",
                    payload=b"opaque-proto-frame",
                    intent="request",
                    lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
                    created_at_ms=0,
                )
                result = sender.submit(message, now_ms=0)
                assert result.accepted
                assert not result.queued
                assert result.custody_mailbox == "node-mailbox"
                assert sender.outbox_count() == 0
                assert mailbox.custody_count() == 1
            finally:
                sender.close()
                mailbox_endpoint.close()
                mailbox.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_wired_progress_subscription_receives_events_across_transports(
    impl: str,
) -> None:
    with _connected_pair(impl) as (receiver_transport, publisher_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receiver = InboxService(
                root / "receiver.sqlite3", MemoryDeliveryTransport()
            )
            receiver_endpoint = ZenohInboxEndpoint(
                receiver_transport,
                receiver,
                "mac",
                progress_node="mac",
            )
            publisher = ZenohDeliveryTransport(
                publisher_transport, _Presence("mac")
            )
            try:
                time.sleep(0.5)
                message = _progress_message()
                assert publisher.deliver_progress("mac", message)

                assert _wait(
                    lambda: receiver.list_progress_events("agent:alice:mac:sender")
                ), "progress event did not reach the wired endpoint"
                (stored,) = receiver.list_progress_events("agent:alice:mac:sender")
                assert stored.message_id == "progress:delivery-9:0"
                assert stored.intent == "progress"
                assert receiver.system_notices("agent:alice:mac:sender") == ()
            finally:
                receiver_endpoint.close()
                receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_unwired_endpoint_never_receives_progress_events(impl: str) -> None:
    """The hop-8b regression guard: no progress_node, no subscription."""

    with _connected_pair(impl) as (receiver_transport, publisher_transport):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receiver = InboxService(
                root / "receiver.sqlite3", MemoryDeliveryTransport()
            )
            receiver_endpoint = ZenohInboxEndpoint(
                receiver_transport,
                receiver,
                "mac",
                notice_node="mac",
            )
            publisher = ZenohDeliveryTransport(
                publisher_transport, _Presence("mac")
            )
            try:
                time.sleep(0.5)
                assert publisher.deliver_progress("mac", _progress_message())
                assert not _wait(
                    lambda: receiver.list_progress_events("agent:alice:mac:sender"),
                    timeout=1.5,
                ), "an endpoint without progress_node must stay deaf"
            finally:
                receiver_endpoint.close()
                receiver.close()


class _FakeRegistration:
    def close(self) -> None:
        pass


class _RecordingSession:
    """Captures declared subscription keys without any zenoh I/O."""

    def __init__(self) -> None:
        self.subscriptions: list[str] = []

    def subscribe(self, key: str, _callback: object) -> _FakeRegistration:
        self.subscriptions.append(key)
        return _FakeRegistration()

    def declare_queryable(self, _key: str, _handler: object) -> _FakeRegistration:
        return _FakeRegistration()


class ZenohProgressSubscriptionDeclarationTests(unittest.TestCase):
    def test_progress_node_controls_the_progress_subscription(self) -> None:
        service = InboxService(
            Path(tempfile.mkdtemp()) / "inbox.sqlite3", MemoryDeliveryTransport()
        )
        try:
            wired_session = _RecordingSession()
            ZenohInboxEndpoint(
                wired_session, service, "mac", progress_node="mac"  # type: ignore[arg-type]
            )
            self.assertIn("mobe/v1/progress/mac/**", wired_session.subscriptions)

            deaf_session = _RecordingSession()
            ZenohInboxEndpoint(
                deaf_session, service, "mac", notice_node="mac"  # type: ignore[arg-type]
            )
            self.assertNotIn(
                "mobe/v1/progress/mac/**", deaf_session.subscriptions
            )
            self.assertIn(
                "mobe/v1/system-notice/mac/**", deaf_session.subscriptions
            )
        finally:
            service.close()


_DELIVERY = InboxMessage(
    message_id="sample-delivery", conversation_id="sample-conversation",
    sender="agent:alice:mac:sender", recipient="agent:bob:pc:receiver",
    payload=b"sample delivery body", intent="request",
    lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
)


_SUBSCRIBERS = pytest.mark.parametrize(("handler", "operation", "kwargs"), [
    ("_on_inbox", "receive", {}),
    ("_on_custody", "accept_custody", {"mailbox_node": "mailbox"}),
    ("_on_system_notice", "receive_system_notice", {}),
    ("_on_progress_event", "receive_progress_event", {}),
])


@_SUBSCRIBERS
def test_subscriber_accepts_encoded_delivery(handler, operation, kwargs, caplog):
    service = Mock(spec=InboxService)
    endpoint = ZenohInboxEndpoint(_RecordingSession(), service, _DELIVERY.recipient, mailbox_node="mailbox")
    frame = zenoh_link.encode_delivery_frame(_DELIVERY)

    getattr(endpoint, handler)(SimpleNamespace(payload=frame))

    getattr(service, operation).assert_called_once_with(_DELIVERY, **kwargs)
    assert not caplog.records


@_SUBSCRIBERS
@pytest.mark.parametrize("error_type", [ValueError, KeyError, TypeError, RecursionError])
def test_subscriber_contains_only_decode_refusals(handler, operation, kwargs, error_type, monkeypatch, caplog):
    service = Mock(spec=InboxService)
    endpoint = ZenohInboxEndpoint(_RecordingSession(), service, _DELIVERY.recipient, mailbox_node="mailbox")
    receive = getattr(endpoint, handler)
    command = getattr(service, operation)
    later = replace(_DELIVERY, message_id="second-delivery")
    decoder = zenoh_link.decode_delivery_frame
    ignored = object()

    def decode(payload):
        if payload is ignored:
            raise error_type("sample delivery body")
        return decoder(payload)

    monkeypatch.setattr(zenoh_link, "decode_delivery_frame", decode)
    for index in range(20):
        receive(SimpleNamespace(payload=ignored))
        if index == 5:
            receive(SimpleNamespace(payload=zenoh_link.encode_delivery_frame(_DELIVERY)))
        if index == 15:
            receive(SimpleNamespace(payload=zenoh_link.encode_delivery_frame(later)))

    assert command.call_args_list == [call(_DELIVERY, **kwargs), call(later, **kwargs)]
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "INBOX_CONTENT_INVALID" in caplog.text
    assert "sample delivery body" not in caplog.text
    assert "sample-delivery" not in caplog.text
    assert "agent:alice:mac:sender" not in caplog.text

    command.side_effect = error_type("command failed")
    with pytest.raises(error_type, match="command failed"):
        receive(SimpleNamespace(payload=zenoh_link.encode_delivery_frame(later)))
    assert len(caplog.records) == 1


@_SUBSCRIBERS
@pytest.mark.parametrize("payload", [b"[]", b"1", b"null", b'"text"'])
def test_subscriber_accepts_only_delivery_objects(handler, operation, kwargs, payload, caplog):
    service = Mock(spec=InboxService)
    endpoint = ZenohInboxEndpoint(_RecordingSession(), service, _DELIVERY.recipient, mailbox_node="mailbox")
    frame = zenoh_link.encode_delivery_frame(_DELIVERY)
    for received in (payload, frame, payload):
        getattr(endpoint, handler)(SimpleNamespace(payload=received))
    getattr(service, operation).assert_called_once_with(_DELIVERY, **kwargs)
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert "INBOX_CONTENT_INVALID" in caplog.text


@pytest.mark.parametrize("field", ["sender", "recipient", "message_id"])
def test_delivery_identity_requires_a_value(field, monkeypatch):
    decoded = json.loads(zenoh_link.encode_delivery_frame(_DELIVERY))
    decoded[field] = ""
    monkeypatch.setattr(zenoh_link.json, "loads", lambda _frame: decoded)
    with pytest.raises(ValueError, match=field):
        zenoh_link.decode_delivery_frame(b"")


@pytest.mark.parametrize(("sender", "recipient", "message_id", "intent"), [
    ("agent:alice:mac:sender", "agent:bob:pc:receiver", "950d6afd-ccec-53c4-a345-6229b8c7e7e4", "request"),
    ("user:u.ou_0123456789abcdef", "agent:bob:pc:receiver", "direct-user-message", "request"),
    ("agent:alice:mac:sender", "user:u.ou_0123456789abcdef", "reply-message", "reply"),
    ("system:mobe:mac", "agent:bob:pc:receiver", "bd3a75a7-f7a8-5114-9332-eccd5de1bf28", "system"),
    ("system:mobe:mac", "pc", "0fd804bd-42ca-592c-a34d-2d3f0d251952", "system"),
    ("agent:alice:mac:sender", "agent:bob:pc:receiver", "996d78bf-04f9-5a75-b3bd-8eb83c056339", "progress"),
    ("agent:alice:mac:sender", "pc", " ", "request"),
])
def test_delivery_identity_preserves_supported_values(sender, recipient, message_id, intent):
    message = replace(_DELIVERY, sender=sender, recipient=recipient, message_id=message_id, intent=intent)
    assert zenoh_link.decode_delivery_frame(zenoh_link.encode_delivery_frame(message)) == message


@pytest.mark.parametrize("field", ["sender", "recipient", "message_id"])
def test_custody_accepts_only_deliveries_with_an_identity(tmp_path, monkeypatch, caplog, field):
    transport = MemoryDeliveryTransport()
    service = InboxService(tmp_path / "custody.sqlite3", transport)
    endpoint = ZenohInboxEndpoint(_RecordingSession(), service, _DELIVERY.recipient, mailbox_node="mailbox")
    later = replace(_DELIVERY, message_id="second-delivery")
    refused = replace(_DELIVERY, message_id="third-delivery")
    decoded = json.loads(zenoh_link.encode_delivery_frame(refused))
    decoded[field] = ""
    try:
        endpoint._on_custody(SimpleNamespace(payload=zenoh_link.encode_delivery_frame(_DELIVERY)))
        with monkeypatch.context() as parse:
            parse.setattr(zenoh_link.json, "loads", lambda _frame: decoded)
            endpoint._on_custody(SimpleNamespace(payload=b""))
        endpoint._on_custody(SimpleNamespace(payload=zenoh_link.encode_delivery_frame(later)))
        assert not service.has_custody(decoded["message_id"])
        assert [record.levelno for record in caplog.records] == [logging.WARNING]
        assert f"code=INBOX_CONTENT_INVALID field={field}" in caplog.text
        transport.set_online(_DELIVERY.recipient, True)
        transport.confirm_direct(_DELIVERY.message_id)
        transport.confirm_direct(later.message_id)
        outcomes = service.retry_custody_due(now_ms=time.time_ns() // 1_000_000)
        assert len(outcomes) == 2
        assert all(result.accepted and not result.queued for result in outcomes)
        assert transport.delivered == [_DELIVERY.message_id, later.message_id]
    finally:
        endpoint.close()
        service.close()


if __name__ == "__main__":
    unittest.main()
