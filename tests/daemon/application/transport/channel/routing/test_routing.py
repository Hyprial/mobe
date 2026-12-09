"""The routed channel surface: notices, reply retries, targets and ps.

Decision (2026-12-03, product rename): ``replyMessageId`` is a uuid5 of a
name that holds the product name, so every literal of it in this file was
recorded again under the new name (owner ruling: the deterministic-id salt
follows the rename, R2). The standard library reproduced the previous value
from the previous name and the new one equals the renamed derivation.

Decision (S9, legacy session methods removed): the cases that pinned
``session.register`` channel telemetry and leases, ``session.heartbeat`` and
``session.refresh`` generation and expiry, register-time supersede and
``session.turn.ended`` reports left with those methods.
"""

from __future__ import annotations

import json
from pathlib import Path
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage, InboxAuthorityUnavailable, SubmissionResult

from ..support import (
    CANONICAL,
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
    register_member,
    system_notice,
)


def test_system_notice_stays_listed_until_its_own_ack_without_fifo_settlement(
    tmp_path: Path,
) -> None:
    inbox = FakeInbox(pending_message(), (system_notice(),))
    app = application(tmp_path, inbox)
    register_member(app)

    first = app.handle(
        "message.pending.list", {"actor": "alice", "sessionRef": "session-1"}
    )
    second = app.handle(
        "message.pending.list", {"actor": "alice", "sessionRef": "session-1"}
    )

    assert [item["intent"] for item in first["messages"]] == ["system", "request"]
    assert first["messages"][0]["messageId"] == "notice-1"
    # A notice has no body to fetch: its whole text is the summary and its
    # bodyBytes is zero (WP3-B: the pending row no longer carries `message`).
    assert first["messages"][0]["kind"] == "notice"
    assert first["messages"][0]["bodyBytes"] == 0
    assert "original-1" in first["messages"][0]["summary"]
    # Observation is a doorbell, never a drain: the same notice comes back on
    # every list until the caller acks that one id (design: notice peek).
    assert [item["intent"] for item in second["messages"]] == ["system", "request"]
    assert second["messages"][0]["messageId"] == "notice-1"
    assert inbox.acks == []


def test_different_text_retry_reports_already_submitted_without_ack_while_pending(
    tmp_path: Path,
) -> None:
    class PendingThenConflictInbox(FakeInbox):
        def submit(self, message: InboxMessage, **_link: object) -> SubmissionResult:
            if self.submitted:
                raise InboxAuthorityUnavailable(
                    "SUBMISSION_RECEIPT_CONFLICT: correlation_id is already "
                    "settled for a different inbox command"
                )
            self.submitted.append(message)
            return SubmissionResult(message.message_id, accepted=True, queued=True)

        def reply_submission_result(self, message_id: str) -> SubmissionResult:
            return SubmissionResult(message_id, accepted=True, queued=True)

    inbox = PendingThenConflictInbox(
        InboxMessage(
            message_id="message-1",
            conversation_id="conversation-1",
            sender="adapter:lark:e2e",
            recipient=CANONICAL,
            payload=json.dumps({"message": "durable body"}).encode(),
            intent="request",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1,
        )
    )
    app = application(tmp_path, inbox)
    register_member(app)

    first = app.handle(
        "message.reply",
        {
            "actor": "alice",
            "sessionRef": "session-1",
            "messageId": "message-1",
            "message": "first answer",
            "summary": "first answer",
        },
    )
    second = app.handle(
        "message.reply",
        {
            "actor": "alice",
            "sessionRef": "session-1",
            "messageId": "message-1",
            "message": "different answer",
            "summary": "different answer",
        },
    )

    assert first["code"] == "REPLY_SETTLEMENT_PENDING"
    assert second == {
        "ok": False,
        "messageId": "message-1",
        "replyMessageId": "4f2c84ab-2a1d-5501-a8ba-9b98958b4cf0",
        "replied": False,
        "acknowledged": False,
        "queued": True,
        "code": "REPLY_ALREADY_SUBMITTED",
        "retryable": False,
        "settled": False,
    }
    assert len(inbox.submitted) == 1
    assert inbox.acks == []
    assert inbox.pending_messages(official_address(app)) != ()


def test_targets_preserve_canonical_interactive_actor_uri(tmp_path: Path) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))

    class Presence:
        def online_actors(self) -> tuple[str, ...]:
            return ("agent:owner:host:hq-adjutant",)

    app._presence = Presence()  # type: ignore[assignment]

    result = app.handle("targets", {})

    assert result["targets"] == [
        {
            "targetKind": "agent",
            "targetUri": "agent:owner:host:hq-adjutant",
            "actor": "agent:owner:host:hq-adjutant",
            "status": "online",
            "deliverable": True,
        }
    ]


def test_ps_exposes_unknown_orphan_process_for_operator_retry(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    orphan = {
        "orphanId": "worker:4242:birth",
        "harnessId": "worker",
        "state": "unknown",
        "observed": True,
        "pid": 4242,
        "marker": "birth",
        "gcAttempts": 3,
        "unknownForMs": 61_000,
        "unknownOverThreshold": True,
    }

    class Providers:
        def status(self) -> tuple[()]:
            return ()

        def orphan_status(self) -> tuple[dict[str, object], ...]:
            return (orphan,)

    app._harnesses = Providers()  # type: ignore[assignment]

    assert app.handle("ps", {})["orphanProcesses"] == [orphan]
