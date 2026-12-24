"""Failed-dispatch diagnostics name errors and ids, never message bodies.

#1911 review: ``assert_dispatch_deliveries`` runs its diagnostics only when a
test fails, and its text then lands in the public CI log.  Three places used
to print raw material: the exception text of every stand-in read, every field
of two dispatch events, and every field of every recorded event.  An exception
raised through a payload carries that payload in its text, so a body could
reach the log.  These tests put a marker where a body would travel and require
it to stay out of the output while the error type and the message ids remain.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from tests.support.actor_hosts import new_actor_host

from .support import (
    RecordingHarnesses,
    RecordingLogger,
    SilentEvents,
    _safe_read,
    assert_dispatch_deliveries,
    build_bridge,
    format_dispatch_diagnostics,
    make_message,
)

MARKER = "BODY-MARKER-do-not-print-7f3a"
RECIPIENT = "agent:op:node-1:worker"


def _marked_events() -> tuple[tuple[str, str, str, dict[str, Any]], ...]:
    return (
        (
            "warn",
            "daemon",
            "dispatch.offer_failed",
            {
                "deliveryId": "m-body",
                "worker": RECIPIENT,
                "detail": f"worker refused: {MARKER}",
            },
        ),
        (
            "warn",
            "daemon",
            "harness.batch.spill_fallback",
            {"agent": RECIPIENT, "errorType": f"SpillUnavailable({MARKER})"},
        ),
        (
            "error",
            "daemon",
            "harness.actor.failed",
            {"actor": "worker", "phase": "origin-claim", "extra": MARKER},
        ),
        ("info", "daemon", "harness.dispatch.offered", {"body": MARKER}),
    )


def _raising(message: str) -> Any:
    def read() -> Any:
        raise RuntimeError(message)

    return read


def test_stand_in_read_reports_the_error_type_and_not_its_text() -> None:
    shown = _safe_read(_raising(f"payload rejected: {MARKER}"))

    assert MARKER not in str(shown)
    assert "RuntimeError" in str(shown)


def test_stand_in_read_still_returns_a_successful_value() -> None:
    assert _safe_read(lambda: ["m-1", "m-2"]) == ["m-1", "m-2"]
    assert _safe_read(lambda: None) is None


def test_event_list_names_events_and_field_names_but_no_field_values() -> None:
    text = format_dispatch_diagnostics(
        _BridgeStandIn(),
        expected=1,
        got=0,
        elapsed_ms=7,
        events=_marked_events(),
    )

    assert MARKER not in text
    for event in (
        "dispatch.offer_failed",
        "harness.batch.spill_fallback",
        "harness.actor.failed",
        "harness.dispatch.offered",
    ):
        assert event in text
    for field in ("deliveryId", "worker", "detail", "agent", "errorType", "phase", "body"):
        assert field in text
    assert "detail=" not in text
    assert "body=" not in text
    assert "'detail': " not in text
    assert "'body': " not in text


def test_dispatch_reason_summary_keeps_ids_and_types_and_drops_error_text() -> None:
    text = format_dispatch_diagnostics(
        _BridgeStandIn(),
        expected=1,
        got=0,
        elapsed_ms=7,
        events=_marked_events(),
    )
    reason = text.split("reason=", 1)[1].split("\n", 1)[0]

    assert MARKER not in reason
    assert "dispatch.offer_failed(deliveryId='m-body'" in reason
    assert "errorType='SpillUnavailable'" in reason
    assert "harness.actor.failed(actor='worker', phase='origin-claim'" in reason


def test_diagnostic_still_names_the_counts_and_the_message_ids() -> None:
    """Redaction must not empty the report: what an operator needs stays."""

    class Inbox:
        def read_origin_claims(self) -> dict[str, Any]:
            return {}

        def pending_messages(self, _recipient: str) -> tuple[Any, ...]:
            return (_Message("m-pending"),)

        def dispatchable_messages(self, _recipient: str) -> tuple[Any, ...]:
            return (_Message("m-pending"), _Message("m-ready"))

        def has_fetched(self, message_id: str) -> bool:
            return message_id == "m-pending"

    stand_in = _BridgeStandIn()
    stand_in.inbox = Inbox()

    text = format_dispatch_diagnostics(
        stand_in,
        expected=2,
        got=1,
        elapsed_ms=9,
        events=(),
    )

    assert text.startswith("_dispatch_harness_deliveries() == 2 failed: got=1 ")
    assert "elapsed_ms=9" in text
    assert "'pending': ['m-pending']" in text
    assert "'dispatchable': ['m-pending', 'm-ready']" in text
    assert "'fetched': {'m-pending': True}" in text
    assert "reason=none" in text


class _Message:
    def __init__(self, message_id: str) -> None:
        self.message_id = message_id


class _Inbox:
    def read_origin_claims(self) -> dict[str, Any]:
        return {}

    def pending_messages(self, _recipient: str) -> tuple[Any, ...]:
        return ()

    def dispatchable_messages(self, _recipient: str) -> tuple[Any, ...]:
        return ()

    def has_fetched(self, _message_id: str) -> bool:
        return False


class _CellDelivery:
    offered: list[Any] = []


class _BridgeStandIn:
    _actor_mode = False
    _dispatch_agent_timeout_ms = 1500
    _blocked_actor = None
    _dispatch_offers = None
    _inflight: dict[str, Any] = {}
    _batch_claims: dict[str, Any] = {}
    _pending_batch_claims: dict[str, Any] = {}
    _pending_batch_fetches: dict[str, Any] = {}
    _pending_settle_results: dict[str, Any] = {}
    _cell_delivery = _CellDelivery()
    harnesses = RecordingHarnesses(("worker",))
    inbox = _Inbox()

    @staticmethod
    def harness_actor_uri(name: str) -> str:
        return f"agent:op:node-1:{name}"


def test_failed_dispatch_on_a_real_bridge_drops_the_marker_and_keeps_the_id(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through ``assert_dispatch_deliveries``: the text pytest prints."""

    db = tmp_path / "inbox.sqlite3"
    host = new_actor_host()
    coordinator = DeliveryCustodyCoordinator(
        db,
        MemoryDeliveryTransport(),
        SilentEvents(),
        node_id="node-1",
        actor_host=host,
    )
    facade = DeliveryCustodyFacade(coordinator, db)
    harnesses = RecordingHarnesses(("worker",), answer=False)
    logger = RecordingLogger()
    bridge = build_bridge(
        tmp_path,
        facade,
        harnesses,
        actor_host=host,
        harness_actor_uri=lambda name: f"agent:op:node-1:{name}",
        actor_mode=False,
        logger=logger,
    )
    try:
        assert facade.receive(
            make_message("m-body", RECIPIENT, body=f"{MARKER} in the payload")
        ).accepted
        monkeypatch.setattr(
            facade,
            "read_origin_claims",
            _raising(f"claims unreadable: {MARKER}"),
        )
        for level, component, event, fields in _marked_events():
            logger(level, component, event, **fields)

        with pytest.raises(AssertionError) as caught:
            assert_dispatch_deliveries(bridge, 5, logger=logger)

        text = str(caught.value)
        assert MARKER not in text
        assert "RuntimeError" in text
        assert "m-body" in text
    finally:
        bridge.stop()
        facade.close()
        host.shutdown()
