"""Real B3 producer results through the public application dispatcher."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.messaging.inbox import (
    AckResult,
    InboxAuthorityTimeout,
    InboxService,
    MemoryDeliveryTransport,
    SubmissionResult,
)
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.application.transport.channel.support import (
    DurableReplyInbox,
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    durable_application,
    pending_message,
    register_member,
    system_notice,
)

from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.daemon.outbox.deadletter.test_outbox_prune import application as outbox_application

from .support import CONSUMER_METHODS, message, params_for, reply_params

PENDING_ROW_FIELDS = {
    "messageId",
    "deliveryId",
    "conversationId",
    "from",
    "to",
    "intent",
    "kind",
    "summary",
    "bodyBytes",
    "origin",
}
BODY_FIELDS = {
    "ok",
    "messageId",
    "conversationId",
    "from",
    "to",
    "intent",
    "summary",
    "message",
    "bodyBytes",
    "origin",
    "pending",
    "fetched",
}


class ImmediateWaitInbox(FakeInbox):
    version = 0

    def wait_for_version(self, _version: int, _seconds: float) -> int:
        raise AssertionError("a zero hold must not sleep or poll the inbox")


class TimeoutReplyInbox(FakeInbox):
    def submit(self, item: Any, **_kwargs: Any) -> SubmissionResult:
        self.submitted.append(item)
        raise InboxAuthorityTimeout("settlement outcome is not known yet")


class DeliveryPendingInbox(FakeInbox):
    def submit(self, item: Any, **_kwargs: Any) -> SubmissionResult:
        self.submitted.append(item)
        return SubmissionResult(
            item.message_id,
            accepted=False,
            queued=False,
            code="REPLY_DELIVERY_PENDING",
        )


class AckFailureInbox(FakeInbox):
    def ack(self, _actor: str, message_id: str) -> AckResult:
        self.acks.append((_actor, message_id))
        return AckResult(message_id, False, "MESSAGE_ACK_UNAVAILABLE")


class PruneInbox(FakeInbox):
    def __init__(self) -> None:
        super().__init__(pending_message())
        self.dry_runs: list[bool] = []

    def prune_outbox(self, **_kwargs: Any) -> tuple[()]:
        self.dry_runs.append(_kwargs["dry_run"])
        return ()


def _session_params(method: str) -> dict[str, Any]:
    return params_for(method)


def _reply_app(tmp_path: Path, inbox: FakeInbox):
    app = application(tmp_path, inbox)
    register_member(app)
    return app


def test_pending_list_real_message_and_notice_rows_match_the_producer(tmp_path: Path) -> None:
    inbox = FakeInbox(pending_message(), (system_notice(),))
    app = application(tmp_path, inbox)
    register_member(app)
    params = {"actor": "alice", "sessionRef": "session-1"}
    expected = app.list_pending_messages("message.pending.list", dict(params))

    actual = app.handle("message.pending.list", params)

    assert actual == expected
    assert set(actual) == {"ok", "messages", "daemonEpoch"}
    assert len(actual["messages"]) == 2
    assert {row["kind"] for row in actual["messages"]} == {"message", "notice"}
    for row in actual["messages"]:
        assert set(row) == PENDING_ROW_FIELDS
    notice = next(row for row in actual["messages"] if row["kind"] == "notice")
    assert notice["bodyBytes"] == 0


@pytest.mark.parametrize("value", [1, 0, "true", None, [], {"legacy": True}])
def test_pending_list_non_boolean_true_fetch_markers_do_not_consume(
    tmp_path: Path, value: Any
) -> None:
    inbox = FakeInbox(pending_message())
    app = application(tmp_path, inbox)
    register_member(app)

    result = app.handle(
        "message.pending.list",
        {"actor": "alice", "sessionRef": "session-1", "fetched": value},
    )

    assert result["ok"] is True
    assert inbox.fetches == []


def test_pending_wait_zero_hold_has_changed_and_idle_real_shapes(tmp_path: Path) -> None:
    app = application(tmp_path, ImmediateWaitInbox(pending_message()))
    register_member(app)
    base = {"actor": "alice", "sessionRef": "session-1", "holdMs": 0}

    changed = app.handle("message.pending.wait", {**base, "knownMessageIds": []})
    idle = app.handle(
        "message.pending.wait", {**base, "knownMessageIds": ["message-1"]}
    )

    assert changed == {
        "ok": True,
        "changed": True,
        "held": False,
        "daemonEpoch": app.epoch,
    }
    assert idle == {
        "ok": True,
        "changed": False,
        "held": True,
        "daemonEpoch": app.epoch,
    }


def test_read_body_real_pending_and_retained_rows(tmp_path: Path) -> None:
    pending_app = application(tmp_path / "pending", FakeInbox(pending_message()))
    register_member(pending_app)
    pending = pending_app.handle(
        "message.read_body", _session_params("message.read_body")
    )
    assert set(pending) == BODY_FIELDS
    assert pending["message"] == "durable body"
    assert pending["pending"] is True
    assert pending["fetched"] is True

    retained_inbox = DurableReplyInbox(pending_message())
    retained_inbox.visible = False
    retained_app = application(tmp_path / "retained", retained_inbox)
    register_member(retained_app)
    retained = retained_app.handle(
        "message.read_body", _session_params("message.read_body")
    )
    assert set(retained) == BODY_FIELDS
    assert retained["message"] == "durable body"
    assert retained["pending"] is False
    assert retained["fetched"] is False


def test_settle_hint_real_keep_and_ack_results(tmp_path: Path) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    register_member(app)

    keep = app.handle("message.settle_hint", _session_params("message.settle_hint"))
    ack = app.handle(
        "message.settle_hint",
        {**_session_params("message.settle_hint"), "messageId": "unknown"},
    )

    assert keep == {"ok": True, "messageId": "message-1", "hint": "keep", "pending": True}
    assert ack == {"ok": True, "messageId": "unknown", "hint": "ack", "pending": False}


def test_ack_real_success_repeat_and_unavailable_results(tmp_path: Path) -> None:
    app = durable_application(tmp_path, actors=("reader",))
    address = register_member(app, "reader")
    assert app._inbox.receive(message(recipient=address)).accepted

    first = app.handle(
        "message.ack", {"actor": "reader", "sessionRef": "session-1", "messageId": "message-1"}
    )
    repeated = app.handle(
        "message.ack", {"actor": "reader", "sessionRef": "session-1", "messageId": "message-1"}
    )
    unavailable = app.handle(
        "message.ack", {"actor": "reader", "sessionRef": "session-1", "messageId": "unknown"}
    )

    assert first == {"ok": True, "messageId": "message-1", "acknowledged": True}
    assert repeated == {
        "ok": True,
        "messageId": "message-1",
        "acknowledged": True,
        "code": "MESSAGE_ALREADY_SETTLED",
    }
    assert unavailable == {
        "ok": False,
        "messageId": "unknown",
        "acknowledged": False,
        "code": "MESSAGE_ACK_UNAVAILABLE",
    }


def test_reply_real_success_and_queued_success_shapes(tmp_path: Path) -> None:
    app = _reply_app(tmp_path, DurableReplyInbox(message()))

    result = app.handle("message.reply", reply_params())

    assert result == {
        "ok": True,
        "messageId": "message-1",
        "replyMessageId": result["replyMessageId"],
        "replied": True,
        "acknowledged": True,
        "queued": True,
    }


def test_reply_content_refusal_is_request_error_and_allows_valid_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, authority,
) -> None:
    app = application(tmp_path / "app", FakeInbox(message()))
    recipient = register_member(app)
    inbox, *_ = authority
    monkeypatch.setattr(app, "_inbox", inbox)
    original = message(recipient=recipient)
    assert inbox.receive(original).accepted
    generation = inbox.generation
    submit = inbox.submit
    with monkeypatch.context() as patch:
        patch.setattr(inbox, "submit", lambda item, **kwargs: submit(
            replace(item, summary=7), **kwargs,
        ))
        with pytest.raises(DaemonRequestError) as rejected:
            app.handle("message.reply", reply_params())
        assert rejected.value.code == ipc_errors.INBOX_CONTENT_INVALID

    assert inbox.pending_messages(recipient) == (original,)
    assert inbox.outbox_items() == ()
    assert inbox.generation == generation
    result = app.handle("message.reply", reply_params(message="corrected reply"))
    assert result["replied"] is True
    assert result["acknowledged"] is True
    assert inbox.pending_messages(recipient) == ()
    reply, = inbox.outbox_items()
    assert reply.message.message_id == result["replyMessageId"]


def test_reply_real_retry_settlement_pending_shape(tmp_path: Path) -> None:
    app = _reply_app(tmp_path, TimeoutReplyInbox(message()))

    result = app.handle("message.reply", reply_params())

    assert result == {
        "ok": False,
        "messageId": "message-1",
        "replyMessageId": result["replyMessageId"],
        "replied": False,
        "acknowledged": False,
        "queued": True,
        "code": "REPLY_SETTLEMENT_PENDING",
        "retryable": True,
        "hint": "the reply is queued; retrying returns its state and never sends different text",
    }


@pytest.mark.parametrize("original_pending", [False, True], ids=["retained", "pending"])
def test_reply_real_ttl_expired_retry_returns_terminal_receipt(
    tmp_path: Path, original_pending: bool
) -> None:
    inbox = DurableReplyInbox(message(sender="adapter:lark:e2e"))
    app = _reply_app(tmp_path, inbox)

    first = app.handle("message.reply", reply_params())
    assert first["code"] == "REPLY_SETTLEMENT_PENDING"
    assert first["queued"] is True

    inbox.settle(accepted=False, code="TTL_EXPIRED")
    inbox.visible = original_pending
    retried = app.handle("message.reply", reply_params())

    assert retried == {
        "ok": False,
        "messageId": "message-1",
        "replyMessageId": first["replyMessageId"],
        "replied": False,
        "acknowledged": False,
        "queued": False,
        "code": "TTL_EXPIRED",
    }
    assert len(inbox.submitted) == 1
    assert inbox.acks == []


def test_reply_real_already_submitted_shape(tmp_path: Path) -> None:
    app = _reply_app(tmp_path, DurableReplyInbox(message()))
    assert app.handle("message.reply", reply_params(summary="first"))["ok"] is True

    result = app.handle("message.reply", reply_params(summary="different"))

    assert result == {
        "ok": False,
        "messageId": "message-1",
        "replyMessageId": result["replyMessageId"],
        "replied": False,
        "acknowledged": False,
        "queued": True,
        "code": "REPLY_ALREADY_SUBMITTED",
        "retryable": False,
        "settled": False,
    }


def test_reply_real_delivery_pending_and_ack_failure_shapes(tmp_path: Path) -> None:
    delivery_app = _reply_app(tmp_path / "delivery", DeliveryPendingInbox(message()))
    delivery = delivery_app.handle("message.reply", reply_params())
    assert delivery == {
        "ok": False,
        "messageId": "message-1",
        "replyMessageId": delivery["replyMessageId"],
        "replied": False,
        "acknowledged": False,
        "queued": False,
        "code": "REPLY_DELIVERY_PENDING",
    }

    ack_app = _reply_app(tmp_path / "ack", AckFailureInbox(message()))
    ack = ack_app.handle("message.reply", reply_params())
    assert ack == {
        "ok": False,
        "messageId": "message-1",
        "replyMessageId": ack["replyMessageId"],
        "replied": True,
        "acknowledged": False,
        "queued": False,
        "code": "MESSAGE_ACK_UNAVAILABLE",
    }


def test_outbox_prune_real_preview_and_write_shapes(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    service = InboxService(tmp_path / "outbox.sqlite3", MemoryDeliveryTransport())
    app = outbox_application(tmp_path, service)

    def close_application() -> None:
        try:
            app._close()
        finally:
            app._close_home_lease()

    request.addfinalizer(close_application)
    now = time.time_ns() // 1_000_000
    assert service.submit(
        message("dead-letter", recipient="channel:legacy", created_at_ms=now),
        now_ms=now,
    ).accepted

    preview = app.handle("outbox.prune", {"dryRun": True})
    result = app.handle("outbox.prune", {})

    assert set(preview) == {"ok", "dryRun", "pruned", "prunedCount", "remainingCount"}
    assert preview["dryRun"] is True
    assert preview["prunedCount"] == 1
    assert preview["remainingCount"] == 1
    assert set(preview["pruned"][0]) == {
        "messageId",
        "recipient",
        "reason",
        "createdAtMs",
        "attempts",
    }
    assert result["ok"] is True
    assert result["dryRun"] is False
    assert result["prunedCount"] == 1
    assert result["remainingCount"] == 0


@pytest.mark.parametrize("value", [False, 1, 0, "true", None, [], {"legacy": True}])
def test_outbox_dry_run_unrelated_json_values_are_not_true(tmp_path: Path, value: Any) -> None:
    inbox = PruneInbox()
    app = application(tmp_path, inbox)

    result = app.handle("outbox.prune", {"dryRun": value})

    assert result["ok"] is True
    assert result["dryRun"] is (value is True)
    assert inbox.dry_runs == [value is True]


def test_real_result_selection_covers_all_seven_methods() -> None:
    assert set(CONSUMER_METHODS) == {
        "message.pending.list",
        "message.pending.wait",
        "message.read_body",
        "message.settle_hint",
        "message.ack",
        "message.reply",
        "outbox.prune",
    }
