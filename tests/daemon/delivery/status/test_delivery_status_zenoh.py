"""The terminal record is pullable over the mesh, after the fact.

Run against the real Zenoh transport on purpose.  A fake session would happily
accept a reply keyed by a wildcard expression; Zenoh will not, and a queryable
that only ever answered concrete keys in tests would fail the first time a
sender asked for everything it had sent.

Decision record (S6 slice A2, 2026-12-22):
- All three live-mesh status pull tests now run on python, rust, and mixed
  python/rust topologies through ``open_transport_session``.
- The two pure unit tests (decoder compatibility and KeySpace layout) stay in
  ``DeliveryStatusPullTests``.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import time
import unittest

import pytest

from mobe.core.domain.messaging.inbox import (
    DEFAULT_HOLD_TTL_MS,
    DeliveryLifecycle,
    DeliveryStatus,
    DeliveryStatusEndpoint,
    HolderReplyCount,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    StatusQueryReport,
    TerminalState,
    conflicting_message_ids,
    encode_status_frame,
    merge_delivery_status,
    query_delivery_status,
)
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
)

TTL_MS = DEFAULT_HOLD_TTL_MS
SENDER = "agent:alice:mac:sender"


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


def _message(message_id: str, *, recipient: str = "agent:bob:pc:worker") -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="dm:alice:bob",
        sender=SENDER,
        recipient=recipient,
        payload=b"opaque-frame",
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=0,
    )


def _await_records(
    session: TransportSessionAuthority, *, expected: int
) -> tuple[object, ...]:
    deadline = time.monotonic() + 5.0
    records: tuple[object, ...] = ()
    while time.monotonic() < deadline:
        records = query_delivery_status(session, SENDER, timeout=1.0).records
        if len(records) >= expected:
            return records
        time.sleep(0.1)
    pytest.fail(f"expected {expected} terminal records, saw {len(records)}")


def _await_report(
    session: TransportSessionAuthority, *, expected_holders: int
) -> StatusQueryReport:
    deadline = time.monotonic() + 10.0
    report = StatusQueryReport()
    while time.monotonic() < deadline:
        report = query_delivery_status(
            session, SENDER, message_id="msg-contested", timeout=2.0
        )
        if len(report.holders) >= expected_holders:
            return report
        time.sleep(0.2)
    pytest.fail(
        f"expected {expected_holders} holders in the set, saw "
        f"{report.holders} from {report.replies} replies"
    )


def _await_replies(
    session: TransportSessionAuthority, *, expected_replies: int
) -> StatusQueryReport:
    deadline = time.monotonic() + 10.0
    report = StatusQueryReport()
    while time.monotonic() < deadline:
        report = query_delivery_status(
            session, SENDER, message_id="msg-contested", timeout=2.0
        )
        if report.replies >= expected_replies:
            return report
        time.sleep(0.2)
    pytest.fail(
        f"expected {expected_replies} replies under one name, saw "
        f"{report.replies} from {report.responded_holders}"
    )


@pytest.mark.parametrize(
    ("holder_impl", "sender_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("rust", "python"),
        ("python", "rust"),
    ],
    ids=[
        "python-python",
        "rust-rust",
        "rust-holder-python-sender",
        "python-holder-rust-sender",
    ],
)
def test_a_sender_pulls_verdicts_recorded_while_it_was_away(
    holder_impl: str, sender_impl: str
) -> None:
    """The sender is absent for the whole time the outcomes happen.

    Its transport is not even opened until both records already exist --
    which is the point: a verdict pushed once, at the moment it was
    decided, would have gone to nobody.
    """

    endpoint_address = free_endpoint()
    holder_transport = open_transport_session(holder_impl, listen=(endpoint_address,))
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        holder = InboxService(
            root / "holder.sqlite3",
            MemoryDeliveryTransport(),
            node_id="node-holder",
        )
        holder.receive(_message("msg-taken"), now_ms=1_000)
        holder.accept_custody(
            _message("msg-evicted"), mailbox_node="node-holder", now_ms=1_000
        )
        holder.retry_custody_due(now_ms=1_000 + TTL_MS + 1)

        status_endpoint = DeliveryStatusEndpoint(
            holder_transport, holder.delivery_status, holder="node-holder"
        )
        sender_transport = open_transport_session(
            sender_impl, connect=(endpoint_address,)
        )
        try:
            time.sleep(0.5)

            everything = _await_records(sender_transport, expected=2)

            assert {record.message_id: record.state for record in everything} == {
                "msg-taken": TerminalState.FETCHED,
                "msg-evicted": TerminalState.EXPIRED,
            }

            one = query_delivery_status(
                sender_transport, SENDER, message_id="msg-evicted", timeout=3.0
            )
            assert len(one.records) == 1
            assert one.records[0].message_id == "msg-evicted"
            assert one.records[0].holder == "node-holder"
            assert one.replies == 1
            assert one.decoded == 1
            assert one.undecodable == ()
            assert one.no_known_loss
            assert one.holders == ("node-holder",)
            assert one.responded_holders == ("node-holder",)

            missing = query_delivery_status(
                sender_transport, SENDER, message_id="msg-never", timeout=1.0
            )
            assert missing.records == ()
            assert missing.replies == 1
            assert missing.responded_holders == ("node-holder",)
            assert missing.no_known_loss
        finally:
            sender_transport.close()
            status_endpoint.close()
            holder.close()
            holder_transport.close()


@pytest.mark.parametrize(
    ("first_impl", "second_impl", "querier_impl"),
    [
        ("python", "python", "python"),
        ("rust", "rust", "rust"),
        ("python", "rust", "rust"),
    ],
    ids=["python", "rust", "mixed-python-rust"],
)
def test_two_holders_answering_one_query_both_reach_the_querier(
    first_impl: str, second_impl: str, querier_impl: str
) -> None:
    """The set must contain every holder that answered, not one of them."""

    first_address = free_endpoint()
    second_address = free_endpoint()
    first_transport = open_transport_session(first_impl, listen=(first_address,))
    try:
        second_transport = open_transport_session(second_impl, listen=(second_address,))
    except BaseException:
        first_transport.close()
        raise
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        recipient = InboxService(
            root / "recipient.sqlite3",
            MemoryDeliveryTransport(),
            node_id="node-recipient",
        )
        recipient.receive(_message("msg-contested"), now_ms=2_000)
        holder = InboxService(
            root / "holder.sqlite3",
            MemoryDeliveryTransport(),
            node_id="node-holder",
        )
        holder.accept_custody(
            _message("msg-contested"), mailbox_node="node-holder", now_ms=1_000
        )
        holder.retry_custody_due(now_ms=1_000 + TTL_MS + 1)

        endpoints = [
            DeliveryStatusEndpoint(
                first_transport,
                recipient.delivery_status,
                holder="node-recipient",
            ),
            DeliveryStatusEndpoint(
                second_transport,
                holder.delivery_status,
                holder="node-holder",
            ),
        ]
        querier = open_transport_session(
            querier_impl, connect=(first_address, second_address)
        )
        try:
            report = _await_report(querier, expected_holders=2)
            assert report.holders == ("node-holder", "node-recipient")
            assert report.responded_holders == ("node-holder", "node-recipient")
            assert report.replies >= 2
            assert report.undecodable == ()
            assert report.no_known_loss
            assert {record.state for record in report.records} == {
                TerminalState.FETCHED,
                TerminalState.EXPIRED,
            }
            assert conflicting_message_ids(report.records) == ("msg-contested",)
            merged = merge_delivery_status(report.records)
            assert len(merged) == 1
            assert merged[0].state == TerminalState.FETCHED
            assert merged[0].holder == "node-recipient"
        finally:
            querier.close()
            for endpoint in endpoints:
                endpoint.close()
            holder.close()
            recipient.close()
            second_transport.close()
            first_transport.close()


@pytest.mark.parametrize(
    ("first_impl", "second_impl", "querier_impl"),
    [
        ("python", "python", "python"),
        ("rust", "rust", "rust"),
        ("rust", "python", "python"),
    ],
    ids=["python", "rust", "mixed-rust-python"],
)
def test_two_daemons_with_one_name_are_counted_not_collapsed(
    first_impl: str, second_impl: str, querier_impl: str
) -> None:
    """A duplicated node identity answers twice under one name."""

    first_address = free_endpoint()
    second_address = free_endpoint()
    first_transport = open_transport_session(first_impl, listen=(first_address,))
    try:
        second_transport = open_transport_session(second_impl, listen=(second_address,))
    except BaseException:
        first_transport.close()
        raise
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        original = InboxService(
            root / "original.sqlite3",
            MemoryDeliveryTransport(),
            node_id="node-dup",
        )
        original.receive(_message("msg-contested"), now_ms=2_000)
        stale_copy = InboxService(
            root / "copy.sqlite3",
            MemoryDeliveryTransport(),
            node_id="node-dup",
        )
        stale_copy.accept_custody(
            _message("msg-contested"), mailbox_node="node-dup", now_ms=1_000
        )
        stale_copy.retry_custody_due(now_ms=1_000 + TTL_MS + 1)

        endpoints = [
            DeliveryStatusEndpoint(
                first_transport,
                original.delivery_status,
                holder="node-dup",
            ),
            DeliveryStatusEndpoint(
                second_transport,
                stale_copy.delivery_status,
                holder="node-dup",
            ),
        ]
        querier = open_transport_session(
            querier_impl, connect=(first_address, second_address)
        )
        try:
            time.sleep(0.5)

            report = _await_replies(querier, expected_replies=2)

            assert report.responded_holders == ("node-dup",)
            assert report.duplicate_holders == (
                HolderReplyCount(holder="node-dup", replies=2, records=2),
            )
            assert conflicting_message_ids(report.records) == ("msg-contested",)
        finally:
            querier.close()
            for endpoint in endpoints:
                endpoint.close()
            original.close()
            stale_copy.close()
            second_transport.close()
            first_transport.close()


class DeliveryStatusPullTests(unittest.TestCase):

    def test_old_decoder_ignores_the_additive_frame_holder(self) -> None:
        record = DeliveryStatus(
            message_id="msg-compatible",
            sender=SENDER,
            recipient="agent:bob:pc:worker",
            state=TerminalState.EXPIRED,
            holder="node-holder",
            reason="DELIVERY_EXPIRED",
            recorded_at_ms=1,
        )
        frame = encode_status_frame((record,), holder="node-holder")

        # This is the pre-change decoder shape: schema + records only.  The
        # additive envelope key must not make an older peer reject the frame.
        value = json.loads(frame)
        if value.get("schema") != "mobe-delivery-status/v1":
            raise ValueError("unsupported delivery status frame schema")
        decoded = tuple(DeliveryStatus.from_json(item) for item in value["records"])

        self.assertEqual(decoded, (record,))
        self.assertEqual(value["holder"], "node-holder")

    def test_status_keys_stay_inside_the_msg_namespace(self) -> None:
        keys = KeySpace()
        self.assertEqual(
            keys.message_status_root(SENDER), f"mobe/v1/msg/status/{SENDER}"
        )
        self.assertEqual(
            keys.message_status(SENDER, "msg-1"), f"mobe/v1/msg/status/{SENDER}/msg-1"
        )
        self.assertEqual(keys.message_status_any(), "mobe/v1/msg/status/**")
        # The agent-entity line owns registry/; the two never overlap.
        self.assertTrue(keys.registry("actor").startswith("mobe/v1/registry/"))


if __name__ == "__main__":
    unittest.main()
