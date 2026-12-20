"""Check sender-visible device receipts against the local terminal ledger."""

import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from mobe.identity import read_login_generation
from tests.daemon.conversations.user_target.user_target_support import conversation_entries, operator_send
from tests.daemon.transport.inbox.test_direct_peer import people as people
from tests.daemon.transport.inbox.test_user_direct import ALICE, BOB
from tests.support.golden.app import golden_daemon as golden_daemon


def send(app, key="question", *, settle=True):
    receipt = operator_send(app, BOB, key, text="body " + key, sender=ALICE)
    pending, = app._inbox.outbox_items()
    if settle:
        app._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
        assert not app._inbox.outbox_items()
    return receipt


def history(app, receipt, who=ALICE):
    rows = conversation_entries(app, who, receipt["conversationId"])
    row, = [entry for entry in rows if entry["messageId"] == receipt["messageId"]]
    assert row["message"] == "body question"
    return row


def database(app):
    return sqlite3.connect(app.mobe_home / "state" / "inbox.sqlite3")


def test_only_the_sender_sees_device_delivery_before_and_after_recording(people):
    first, second = people
    receipt = send(first, settle=False)
    assert read_login_generation(first.mobe_home)
    before = history(first, receipt)
    assert "deliveryReceipt" not in before
    pending, = first._inbox.outbox_items()
    first._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    for _ in range(2):
        for actor in (ALICE, "user:" + first.owner):
            assert history(first, receipt, actor) == {**before, "deliveryReceipt": "delivered"}
        assert "deliveryReceipt" not in history(second, receipt, BOB)
        for app in people:
            assert not app._conversation_recorder.run_once().failed


@pytest.mark.parametrize(("state", "reason", "expected"), [
    ("expired", "TTL_EXPIRED", "expired"),
    ("expired", "HOLD_CAPACITY_EXCEEDED", None),
    ("expired", "RETRY_EXHAUSTED", None),
    ("refused", "ACK_RECEIVED", None),
    ("fetched", "OTHER", None),
])
def test_only_direct_terminal_evidence_counts(people, state, reason, expected):
    app = people[0]
    receipt = send(app)
    with closing(database(app)) as db, db:
        db.execute("UPDATE delivery_status SET state=?, reason=?", (state, reason))
    row = history(app, receipt)
    if expected:
        assert row["deliveryReceipt"] == expected
    else:
        assert "deliveryReceipt" not in row


@pytest.mark.parametrize("conflict", [
    "sender", "recipient", "conversation_id", "idempotency_key", "stale", "purged", "payload", "digest",
    "wrong-pin", "outbox", "custody", "missing", "both-keys",
])
def test_conflicting_or_unfinished_evidence_is_not_delivery(people, conflict, monkeypatch):
    app = people[0]
    receipt = send(app)
    assert not app._conversation_recorder.run_once().failed
    assert history(app, receipt)["deliveryReceipt"] == "delivered"
    if conflict == "payload":
        lookup = app._inbox.history_receipts

        def changed(sender, messages):
            with closing(database(app)) as db, db:
                db.execute("UPDATE sender_copies SET payload=?", (b'{"message":"different"}',))
            return lookup(sender, messages)

        monkeypatch.setattr(app._inbox, "history_receipts", changed)
        assert "deliveryReceipt" not in history(app, receipt)
        return
    with closing(database(app)) as db, db:
        if conflict == "both-keys":
            db.execute("UPDATE sender_copies SET idempotency_key='unrelated'")
            db.execute("UPDATE delivery_status SET idempotency_key='unrelated'")
        elif conflict == "digest":
            db.execute("UPDATE sender_copies SET body_payload_sha256=?", ("0" * 64,))
        elif conflict == "wrong-pin":
            db.execute("UPDATE sender_copies SET reply_device=NULL")
        elif conflict == "purged":
            db.execute("UPDATE delivery_status SET purge_after_ms=0")
        elif conflict == "stale":
            db.execute("UPDATE delivery_status SET recorded_at_ms=1")
        elif conflict == "missing":
            db.execute("DELETE FROM delivery_status")
        elif conflict in {"outbox", "custody"}:
            fields = "message_id,conversation_id,sender,recipient,payload,intent,lifecycle,created_at_ms"
            extra = ",mailbox_node,accepted_at_ms" if conflict == "custody" else ""
            values = ",'remote',1" if extra else ""
            db.execute(
                f"INSERT INTO {conflict} ({fields},expires_at_ms,next_attempt_ms{extra}) "
                f"SELECT {fields},1,1{values} FROM sender_copies"
            )
        else:
            db.execute(f"UPDATE delivery_status SET {conflict}='different'")
    assert "deliveryReceipt" not in history(app, receipt)


@pytest.mark.parametrize("cause", ["logged-out", "session", "adapter", "delegate", "generation", "read-error", "identity-read-error"])
def test_unavailable_or_unauthorized_evidence_preserves_history(people, monkeypatch, cause):
    app = people[0]
    receipt = send(app)
    invocation = []
    lookup = app._inbox.history_receipts

    def read(*args):
        invocation.append(args)
        if cause == "read-error":
            raise sqlite3.OperationalError("local read failed")
        return lookup(*args)

    monkeypatch.setattr(app._inbox, "history_receipts", read)
    original = app._history_caller

    def caller(*args):
        identity = original(*args)
        if cause == "delegate":
            return replace(identity, on_behalf_of=ALICE)
        if cause in {"session", "adapter"}:
            return replace(identity, via=cause)
        return identity

    monkeypatch.setattr(app, "_history_caller", caller)
    if cause in {"logged-out", "generation"}:
        from mobe.core.app.application.messaging.inbox_surface.history import receipts

        generation = iter([1, 2])
        monkeypatch.setattr(receipts, "read_login_generation", lambda _: None if cause == "logged-out" else next(generation))
    if cause == "identity-read-error":
        from mobe.core.app.application.messaging.inbox_surface.history import receipts

        def unavailable(home):
            raise OSError("identity storage unavailable")

        monkeypatch.setattr(receipts, "read_login_generation", unavailable)
    assert "deliveryReceipt" not in history(app, receipt)
    assert len(invocation) == int(cause in {"generation", "read-error"})


def test_direct_reply_confirms_only_to_its_own_sender(people):
    first, second = people
    question = send(first)
    reply = second.handle("message.reply", {
        "from": BOB, "messageId": question["messageId"], "message": "answer", "summary": "answer",
    })
    if reply["queued"]:
        pending, = second._inbox.outbox_items()
        second._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    for app, user in ((first, ALICE), (second, BOB)):
        entries = conversation_entries(app, user, question["conversationId"])
        assert {row["messageId"] for row in entries} == {question["messageId"], reply["replyMessageId"]}
        for row in entries:
            if row["from"] == user:
                assert row["deliveryReceipt"] == "delivered"
            else:
                assert "deliveryReceipt" not in row


@pytest.mark.parametrize("key", ["answer", "reply:by-operator"])
def test_send_with_reply_to_projects_only_its_own_confirmed_receipt(people, key):
    first, second = people
    question = send(first)
    reply = second.handle("message.send", {
        "from": BOB, "to": [ALICE], "replyTo": question["messageId"],
        "message": "answer", "summary": "answer", "idempotencyKey": key,
    })
    assert reply["conversationId"] == question["conversationId"]
    pending, = second._inbox.outbox_items()
    assert pending.message.message_id == reply["messageId"]
    assert pending.message.intent == "reply"
    second._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    assert not second._inbox.outbox_items()
    with closing(database(second)) as db:
        assert db.execute(
            "SELECT state, reason FROM delivery_status WHERE message_id=?", (reply["messageId"],),
        ).fetchone() == ("fetched", "ACK_RECEIVED")

    def answer(app, who):
        rows = conversation_entries(app, who, reply["conversationId"])
        row, = [entry for entry in rows if entry["messageId"] == reply["messageId"]]
        assert row["message"] == "answer"
        return row

    for _ in range(2):
        assert "deliveryReceipt" not in answer(first, ALICE)
        assert answer(second, BOB).get("deliveryReceipt") == "delivered"
        for app in people:
            assert not app._conversation_recorder.run_once().failed
    with closing(database(second)) as db, db:
        db.execute("UPDATE sender_copies SET idempotency_key='unrelated' WHERE message_id=?", (reply["messageId"],))
        db.execute("UPDATE delivery_status SET idempotency_key='unrelated' WHERE message_id=?", (reply["messageId"],))
    assert "deliveryReceipt" not in answer(second, BOB)


def test_a_local_edit_cannot_reuse_the_original_device_receipt(people, monkeypatch):
    app, receiver = people
    with monkeypatch.context() as patched:
        patched.setattr(app, "_orgfs_runtime", app._require_orgfs_runtime())
        receipt = send(app)
        assert not app._conversation_recorder.run_once().failed
        assert history(app, receipt)["deliveryReceipt"] == "delivered"
        head, = app.handle("conversations.list", {"from": ALICE})["conversations"]
        app.handle("conversations.block.edit", {
            "from": ALICE, "conversationId": head["conversationId"],
            "blockId": receipt["messageId"], "message": "local revision",
        })
        edited, = conversation_entries(app, ALICE, receipt["conversationId"])
        assert edited["message"] == "local revision" and edited["editedAtMs"] > 0
        assert history(receiver, receipt, BOB)["message"] == "body question"
        assert "deliveryReceipt" not in edited


@pytest.mark.parametrize("terminal", ["delivered", "expired"])
def test_late_receipt_wakes_the_sender_document_only_after_commit(people, monkeypatch, terminal):
    app, receiver = people
    receipt = send(app, settle=False)
    head, = app.handle("conversations.list", {"from": ALICE})["conversations"]
    assert "deliveryReceipt" not in history(app, receipt)
    service = app._inbox_coordinator._active_handler._service
    notices = []

    def notify(document, *, reset, direct):
        notices.append((document, reset, service._db.in_transaction, direct))

    monkeypatch.setattr(app._subscriptions, "history", notify)
    monkeypatch.setattr(service, "_on_history_commit", app._notify_inbox_history)
    pending, = app._inbox.outbox_items()
    now = pending.expires_at_ms if terminal == "expired" else pending.next_attempt_ms + 1
    app._inbox.retry_due(now_ms=now)
    assert history(app, receipt)["deliveryReceipt"] == terminal
    app._inbox.retry_due(now_ms=now + 1)
    assert notices == [(head["conversationId"], True, False, frozenset((ALICE, BOB)))]
    assert not app._inbox.outbox_items()
    if terminal == "delivered":
        assert "deliveryReceipt" not in history(receiver, receipt, BOB)


def test_history_notification_failure_cannot_undo_a_confirmed_delivery(people, monkeypatch):
    app, receiver = people
    receipt = send(app, settle=False)
    pending, = app._inbox.outbox_items()
    service = app._inbox_coordinator._active_handler._service
    attempted = []

    def unavailable(message):
        attempted.append(message.message_id)
        raise RuntimeError("subscription unavailable")

    monkeypatch.setattr(service, "_on_history_commit", unavailable)
    app._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    assert not app._inbox.outbox_items()
    assert history(app, receipt)["deliveryReceipt"] == "delivered"
    assert history(receiver, receipt, BOB)["message"] == "body question"
    assert attempted == [receipt["messageId"]]


@pytest.mark.parametrize("agent", [False, True])
def test_service_receipt_refresh_is_limited_to_human_senders(tmp_path, agent):
    from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
    from mobe.kernel import canonical_agent_uri
    from tests.daemon.transport.inbox.test_user_direct import question

    notices = []
    transport = MemoryDeliveryTransport()
    msg = question()
    if agent:
        msg = replace(msg, sender=canonical_agent_uri("owner", "node", "assistant"),
                      reply_device="agent-dm:" + "a" * 64)
        assert msg.agent_direct
    service = InboxService(tmp_path / "sender", transport, on_history_commit=notices.append)
    try:
        assert service.submit(msg, now_ms=100).queued
        assert len(notices) == 1
        notices.clear()
        pending, = service.outbox_items()
        service.retry_due(now_ms=pending.next_attempt_ms + 1)
        assert not notices
        transport.confirm_direct(msg.message_id)
        pending, = service.outbox_items()
        service.retry_due(now_ms=pending.next_attempt_ms + 1)
        assert not service.outbox_items()
        assert [m.message_id for m in notices] == ([] if agent else [msg.message_id])
    finally:
        service.close()


def test_history_batches_only_the_requested_page_and_never_resends(people, monkeypatch):
    app = people[0]
    for key in ("first", "second", "third"):
        send(app, key)
    head, = app.handle("conversations.list", {"from": ALICE})["conversations"]
    lookup = app._inbox.history_receipts
    calls = []

    def read(sender, rows):
        calls.append((sender, [row.message_id for row in rows]))
        return lookup(sender, rows)

    monkeypatch.setattr(app._inbox, "history_receipts", read)
    params = {"from": ALICE, "conversationId": head["conversationId"], "limit": 2, "mode": "tail"}
    page = app.handle("conversations.history", params)["entries"]
    assert len(page) == 2
    assert all(row["deliveryReceipt"] == "delivered" for row in page)
    assert calls == [(ALICE, [row["messageId"] for row in page])]
    assert not app._inbox.outbox_items()
    with pytest.raises(ValueError):
        lookup(ALICE, [None] * 201)
