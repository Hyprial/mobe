"""A reply to the local owner uses the bound UID, before settling the question."""

import json

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors, reply_message_id
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import settle, stored
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, boot_with_bound_owner
from tests.support.golden.app import ALPHA, golden_daemon as golden_daemon


def _ask(app, sender):
    return app.handle("message.send", {
        "from": sender, "to": [ALPHA], "summary": "question", "message": "ready?",
        "idempotencyKey": "owner-to-worker",
    }, _trusted_message_origin="daemon")


def _answer(app, question):
    return app.handle("message.reply", {
        **session(ALPHA), "messageId": question["messageId"], "summary": "answer", "message": "ready",
    }, _trusted_message_origin="ipc")


def test_agent_reply_to_bound_owner_has_one_local_row_and_settles_original(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    question = _ask(app, BOUND_TARGET)
    answer = _answer(app, question)
    assert answer["replied"] and answer["acknowledged"] and not answer["queued"]
    mid = answer["replyMessageId"]
    row, = app._inbox.pending_messages(BOUND_TARGET)
    assert (row.message_id, row.sender, row.conversation_id) == (mid, ALPHA, question["conversationId"])
    assert not any(row.message_id == question["messageId"] for row in app._inbox.pending_messages(ALPHA))
    assert set(stored(app, mid)) == {"inbox", "sender_copies"}
    assert settle(booted).sources(mid) == ["inbox", "sender_copies"]
    assert not app._inbox.pending_messages(BOUND_TARGET)
    assert not booted.daemon.user_delivery.requests


def test_reply_after_binding_loss_keeps_original_and_writes_no_reply(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    settings = app.mobe_home / "settings.json"
    question = _ask(app, BOUND_TARGET)
    data = json.loads(settings.read_text())
    del data["homeAccount"]
    settings.write_text(json.dumps(data))
    with pytest.raises(DaemonRequestError) as refused:
        _answer(app, question)
    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert any(row.message_id == question["messageId"] for row in app._inbox.pending_messages(ALPHA))
    assert not stored(app, reply_message_id(question["messageId"]))
    assert not booted.daemon.user_delivery.requests
