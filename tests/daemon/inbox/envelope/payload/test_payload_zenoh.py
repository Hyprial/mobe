"""Wire option B end to end: two actor-owned inboxes over a real Zenoh link.

The sender composes its network transport as the daemon does
(``stamped_network_transport``); the recipient receives through
``ZenohInboxEndpoint`` -> ``DeliveryCustodyFacade`` -> inbox actor ->
``receive`` / ``accept_custody``.  The frame on the wire carries the payload
envelope; what either inbox stores never does.

Decision record (S6 slice A3, 2026-12-22):
- ``test_a_direct_delivery_adopts_the_envelope_through_the_composed_path`` runs
  on python, rust, and both mixed python/rust directions.
- ``test_a_custody_transfer_adopts_the_envelope_through_the_composed_path`` runs
  on both python and rust.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    MemoryDeliveryTransport,
    RetryPolicy,
    ZenohInboxEndpoint,
    stamped_network_transport,
)
from mobe.core.domain.messaging.inbox.contracts.api import DeliveryTransport
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.kernel import mint_thread_id
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)

THREAD = mint_thread_id(b"payload-zenoh-thread")
SENDER = "agent:op:mac:driver"
RECIPIENT = "agent:op:pc:reader"
PAYLOAD = json.dumps(
    {"message": "over zenoh", "origin": {"via": "session"}}, separators=(",", ":")
).encode()


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


class _Presence:
    def __init__(self, actor: str | None = None, mailbox: str | None = None) -> None:
        self._actor = actor
        self._mailbox = mailbox

    def actor_online(self, actor: str) -> bool:
        return actor == self._actor

    def online_mailboxes(self) -> tuple[str, ...]:
        return (self._mailbox,) if self._mailbox else ()


class _DiscardEvents:
    def publish(self, _event: object) -> None:
        pass


def _facade(database: Path, transport: DeliveryTransport, node: str) -> DeliveryCustodyFacade:
    coordinator = DeliveryCustodyCoordinator(
        database, transport, _DiscardEvents(), retry_policy=RetryPolicy(), node_id=node, actor_host=new_actor_host()
    )
    return DeliveryCustodyFacade(coordinator, database)


def _message() -> InboxMessage:
    return InboxMessage(
        message_id="m-zenoh-1",
        conversation_id="c-zenoh",
        sender=SENDER,
        recipient=RECIPIENT,
        payload=PAYLOAD,
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=time.time_ns() // 1_000_000,
    ).with_envelope(thread_id=THREAD)


@contextmanager
def _link(
    receiver_impl: str, sender_impl: str
) -> Iterator[tuple[TransportSessionAuthority, TransportSessionAuthority]]:
    endpoint = free_endpoint()
    receiver = open_transport_session(receiver_impl, listen=(endpoint,))
    try:
        sender = open_transport_session(sender_impl, connect=(endpoint,))
    except BaseException:
        receiver.close()
        raise
    try:
        wait_pair_connected(receiver, sender)
        yield receiver, sender
    finally:
        sender.close()
        receiver.close()


def _wait(predicate: object, what: str) -> None:
    deadline = time.monotonic() + 5.0
    while not predicate():  # type: ignore[operator]
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


def _rows(database: Path, sql: str) -> list[tuple[object, ...]]:
    connection = sqlite3.connect(database)
    try:
        return [tuple(row) for row in connection.execute(sql).fetchall()]
    finally:
        connection.close()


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
def test_a_direct_delivery_adopts_the_envelope_through_the_composed_path(
    tmp_path: Path, receiver_impl: str, sender_impl: str
) -> None:
    with _link(receiver_impl, sender_impl) as (receiver_session, sender_session):
        receiver = _facade(tmp_path / "receiver.sqlite3", MemoryDeliveryTransport(), "pc")
        endpoint = ZenohInboxEndpoint(receiver_session, receiver, RECIPIENT)
        sender = _facade(
            tmp_path / "sender.sqlite3",
            stamped_network_transport(
                sender_session, _Presence(RECIPIENT), receipt_timeout=2.0, origin_node="mac"
            ),
            "mac",
        )
        try:
            time.sleep(0.5)
            message = _message()
            submitted = sender.submit(message, now_ms=message.created_at_ms)
            assert submitted.accepted
            _wait(lambda: receiver.pending_messages(RECIPIENT), "the delivery")
            (stored,) = receiver.pending_messages(RECIPIENT)
            assert stored.payload == PAYLOAD
            assert stored.thread_id == THREAD
            assert _rows(tmp_path / "sender.sqlite3", "SELECT payload FROM sender_copies") == [
                (PAYLOAD,)
            ]
        finally:
            sender.close()
            endpoint.close()
            receiver.close()


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_a_custody_transfer_adopts_the_envelope_through_the_composed_path(
    tmp_path: Path, impl: str
) -> None:
    with _link(impl, impl) as (holder_session, sender_session):
        holder = _facade(tmp_path / "holder.sqlite3", MemoryDeliveryTransport(), "pc")
        endpoint = ZenohInboxEndpoint(holder_session, holder, "pc", mailbox_node="pc")
        sender = _facade(
            tmp_path / "sender.sqlite3",
            stamped_network_transport(
                sender_session, _Presence(mailbox="pc"), receipt_timeout=2.0, origin_node="mac"
            ),
            "mac",
        )
        try:
            time.sleep(0.5)
            message = _message()
            assert sender.submit(message, now_ms=message.created_at_ms).accepted
            query = "SELECT payload, thread_id FROM custody"
            _wait(lambda: _rows(tmp_path / "holder.sqlite3", query), "the custody row")
            assert _rows(tmp_path / "holder.sqlite3", query) == [(PAYLOAD, THREAD)]
        finally:
            sender.close()
            endpoint.close()
            holder.close()
