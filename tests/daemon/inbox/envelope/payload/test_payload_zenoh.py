"""Wire option B end to end: two actor-owned inboxes over a real Zenoh link.

The sender composes its network transport as the daemon does
(``stamped_network_transport``); the recipient receives through
``ZenohInboxEndpoint`` -> ``DeliveryCustodyFacade`` -> inbox actor ->
``receive`` / ``accept_custody``.  The frame on the wire carries the payload
envelope; what either inbox stores never does.

Decision record (S6 slice A3, 2026-12-22; updated 2026-12-26 for #2759):
- ``test_a_direct_delivery_adopts_the_envelope_through_the_composed_path`` runs
  on python, rust, and both mixed python/rust directions.
- ``test_a_custody_transfer_adopts_the_envelope_through_the_composed_path`` runs
  on both python and rust.
- Both tests use ``stamped_network_transport``'s production ``1.0s`` receipt
  timeout so the inner network wait stays strictly below
  ``DeliveryCustodyFacade``'s ``2.0s`` outer call timeout.
- Both tests prove readiness of ``ZenohInboxEndpoint``'s actual subscription
  and receipt queryable routes with a disposable probe key before calling
  ``sender.submit``, instead of sleeping a fixed ``0.5s``.  Each probe passes
  the remaining budget (capped at ``0.2s``) to ``put(..., timeout=...)`` and
  ``get(..., timeout=...)``; ``TransportSessionAuthority._query`` keeps an
  outer actor call wait of ``max(self._timeout, query_timeout + 5.0)``, so the
  readiness timeout bounds the probe loop on a responsive transport actor while
  a wedged transport actor remains bounded by the session authority timeout.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time
from uuid import uuid4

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
from mobe.core.runtime.ports import KeySpace, TransportSample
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
_PROBE_PAYLOAD = b"readiness"
_PROBE_READY = b"ready"
_READY_TIMEOUT_SECONDS = 10.0


class _ReadinessEndpoint(ZenohInboxEndpoint):
    """Prove the endpoint's own subscription and receipt routes with a disposable key."""

    def __init__(
        self,
        session: TransportSessionAuthority,
        service: DeliveryCustodyFacade,
        actor: str,
        *,
        receipt_sender: str,
        mailbox_node: str | None = None,
    ) -> None:
        probe_id = f"readiness-{uuid4().hex}"
        keys = KeySpace()
        self._probe_inbox = keys.inbox(actor, probe_id)
        self._probe_receipt = keys.receipt(receipt_sender, probe_id)
        self._inbox_ready = threading.Event()
        self._probe_custody = (
            keys.custody(mailbox_node, probe_id) if mailbox_node is not None else None
        )
        self._probe_custody_receipt = (
            keys.custody_receipt(receipt_sender, probe_id)
            if mailbox_node is not None
            else None
        )
        self._custody_ready = threading.Event()
        super().__init__(session, service, actor, mailbox_node=mailbox_node)

    def _on_inbox(self, sample: TransportSample) -> None:
        if str(sample.key) == self._probe_inbox and sample.payload == _PROBE_PAYLOAD:
            self._inbox_ready.set()
            return
        super()._on_inbox(sample)

    def _receipt(self, key: str) -> bytes | None:
        if key == self._probe_receipt:
            return _PROBE_READY if self._inbox_ready.is_set() else None
        return super()._receipt(key)

    def _on_custody(self, sample: TransportSample) -> None:
        if (
            self._probe_custody is not None
            and str(sample.key) == self._probe_custody
            and sample.payload == _PROBE_PAYLOAD
        ):
            self._custody_ready.set()
            return
        super()._on_custody(sample)

    def _custody_receipt(self, key: str) -> bytes | None:
        if (
            self._probe_custody_receipt is not None
            and key == self._probe_custody_receipt
        ):
            return _PROBE_READY if self._custody_ready.is_set() else None
        return super()._custody_receipt(key)

    def _wait_route(
        self,
        sender: TransportSessionAuthority,
        put_key: str,
        receipt_key: str,
        seen: threading.Event,
        label: str,
        *,
        timeout: float = _READY_TIMEOUT_SECONDS,
    ) -> None:
        """Poll the endpoint's own subscription and receipt queryable within ``timeout``.

        Each probe passes the remaining budget (capped at 0.2s) to both
        ``sender.put(..., timeout=...)`` and ``sender.get(..., timeout=...)``.
        ``TransportSessionAuthority._query`` keeps an outer actor call wait of
        ``max(self._timeout, query_timeout + 5.0)``, so on a responsive actor
        this wait exits once ``timeout`` elapses (plus at most one in-flight
        probe step), while a wedged transport actor stays bounded by the
        session authority timeout.
        """
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            if not seen.is_set():
                try:
                    sender.put(put_key, _PROBE_PAYLOAD, timeout=min(0.2, remaining))
                except TimeoutError:
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                seen.wait(min(0.1, remaining))
            if not seen.is_set():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                samples = sender.get(receipt_key, timeout=min(0.2, remaining))
            except TimeoutError:
                continue
            if any(sample.payload == _PROBE_READY for sample in samples):
                return
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(0.01, remaining))
        pytest.fail(f"{label} route did not become ready within {timeout:.1f}s")

    def wait_for_direct_route_from(
        self,
        sender: TransportSessionAuthority,
        *,
        timeout: float = _READY_TIMEOUT_SECONDS,
    ) -> None:
        self._wait_route(
            sender,
            self._probe_inbox,
            self._probe_receipt,
            self._inbox_ready,
            f"direct inbox ({self._actor})",
            timeout=timeout,
        )

    def wait_for_custody_route_from(
        self,
        sender: TransportSessionAuthority,
        *,
        timeout: float = _READY_TIMEOUT_SECONDS,
    ) -> None:
        assert self._probe_custody is not None
        assert self._probe_custody_receipt is not None
        self._wait_route(
            sender,
            self._probe_custody,
            self._probe_custody_receipt,
            self._custody_ready,
            f"custody ({self._mailbox_node})",
            timeout=timeout,
        )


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
        endpoint = _ReadinessEndpoint(
            receiver_session, receiver, RECIPIENT, receipt_sender=SENDER
        )
        sender = _facade(
            tmp_path / "sender.sqlite3",
            stamped_network_transport(sender_session, _Presence(RECIPIENT), origin_node="mac"),
            "mac",
        )
        try:
            endpoint.wait_for_direct_route_from(sender_session)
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
        endpoint = _ReadinessEndpoint(
            holder_session, holder, "pc", receipt_sender=SENDER, mailbox_node="pc"
        )
        sender = _facade(
            tmp_path / "sender.sqlite3",
            stamped_network_transport(sender_session, _Presence(mailbox="pc"), origin_node="mac"),
            "mac",
        )
        try:
            endpoint.wait_for_custody_route_from(sender_session)
            message = _message()
            assert sender.submit(message, now_ms=message.created_at_ms).accepted
            query = "SELECT payload, thread_id FROM custody"
            _wait(lambda: _rows(tmp_path / "holder.sqlite3", query), "the custody row")
            assert _rows(tmp_path / "holder.sqlite3", query) == [(PAYLOAD, THREAD)]
        finally:
            sender.close()
            endpoint.close()
            holder.close()
