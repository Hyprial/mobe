"""Distinguish a message.reply from a message.send with replyTo at the gateway."""

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import QUEUE_TABLES, queue_rows, settle
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, operator_send, record_ends,
)
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent, install_cell, push_cell


REPLY_RECIPIENT = BOUND_TARGET


def test_message_reply_to_the_owner_is_recorded_and_not_pushed(golden_daemon, monkeypatch) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)
    question = operator_send(app, ALPHA, "reply-unpushed")["messageId"]

    replied = app.handle("message.reply", {
        **session(ALPHA), "messageId": question, "message": "answer", "summary": "answer",
    })
    settle(booted)

    assert booted.daemon.user_delivery.requests == []
    assert booted.daemon.gateway.calls == []
    assert record_ends(app, replied["replyMessageId"]) == {
        ("inbox", ALPHA, REPLY_RECIPIENT), ("sender_copies", ALPHA, REPLY_RECIPIENT),
    }
    assert app._inbox.pending_messages(REPLY_RECIPIENT) == ()


@pytest.mark.parametrize("entry", ["public", "internal-uid", "empty-display", "retired-display"])
@pytest.mark.parametrize("sender_bound", [True, False], ids=["sender-cell", "retained-user-agent"])
def test_message_send_with_reply_to_uses_the_permitted_owner_copy_route(
    golden_daemon, monkeypatch, entry, sender_bound
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)
    if sender_bound:
        agent = app.agents.require("alpha")
        install_cell(app, push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    recipient = BOUND_TARGET if entry == "internal-uid" else REPLY_RECIPIENT
    question = operator_send(app, ALPHA, "reply-pushed", sender=recipient)["messageId"]

    params = {**session(ALPHA), "summary": "answer", "message": "answer",
              "replyTo": question, "idempotencyKey": "key-reply-pushed-answer"}
    if entry in {"empty-display", "retired-display"}:
        invalid = "user:" if entry == "empty-display" else OWNER_USER
        before = {table: queue_rows(app, table) for table in QUEUE_TABLES}
        with pytest.raises(DaemonRequestError) as refused:
            app.handle("message.send", {**params, "to": [invalid]})
        expected = ipc_errors.UNSUPPORTED_TARGET if entry == "empty-display" else ipc_errors.TARGET_UNRESOLVED
        assert refused.value.code == expected
        assert refused.value.data == {"target": invalid}
        assert {table: queue_rows(app, table) for table in QUEUE_TABLES} == before
        assert not booted.daemon.gateway.calls and not booted.daemon.user_delivery.requests
        return
    if entry == "internal-uid":
        answer = app._send_local_user_message(recipient, params)
    else:
        answer = app.handle("message.send", {**params, "to": [recipient]})

    [delivery] = answer["deliveries"]
    assert delivery["accepted"] and delivery["target"] == recipient
    fallback = "user-agent" if recipient == OWNER_USER else None
    via = "cell" if sender_bound else fallback
    assert (delivery["pushed"], delivery.get("via")) == (via is not None, via)
    assert [call[0] for call in booted.daemon.gateway.calls] == (["oc_dm_chat"] if via else [])
    assert booted.daemon.user_delivery.requests == []
