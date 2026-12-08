"""Distinguish a message.reply from a message.send with replyTo at the gateway."""

import pytest

from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import settle
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, operator_send, record_ends,
)
from tests.support.golden.app import ADAPTER, ALPHA, golden_daemon as golden_daemon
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


@pytest.mark.parametrize(("sender_bound", "via"), [(True, "cell"), (False, None)],
                         ids=["sender-cell", "retained-user-agent"])
def test_message_send_with_reply_to_uses_the_permitted_owner_copy_route(golden_daemon, monkeypatch, sender_bound, via) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    bind_user_agent(app, ADAPTER)
    if sender_bound:
        agent = app.agents.require("alpha")
        install_cell(app, push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    question = operator_send(app, ALPHA, "reply-pushed")["messageId"]

    answer = app.handle("message.send", {
        **session(ALPHA), "to": [REPLY_RECIPIENT], "summary": "answer", "message": "answer",
        "replyTo": question, "idempotencyKey": "key-reply-pushed-answer",
    })

    [delivery] = answer["deliveries"]
    assert delivery["accepted"] and delivery["target"] == REPLY_RECIPIENT
    if via is None:
        assert delivery["pushed"] is False and "via" not in delivery
        assert booted.daemon.gateway.calls == []
    else:
        assert (delivery["pushed"], delivery["via"]) == (True, via)
        assert [call[0] for call in booted.daemon.gateway.calls] == ["oc_dm_chat"]
    assert booted.daemon.user_delivery.requests == []
