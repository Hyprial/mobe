"""Who said an answer stored before #2979, when the owner answering for an Agent was still the sender.

``_answered`` stores the row as those versions did: from the owner, to the owner, the Agent only in ``origin``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.app.application.messaging.inbox_surface.history.speaker import name_speaker
from mobe.core.domain.messaging.conversations.ids import endpoint_key
from mobe.kernel import reply_message_id
from tests.daemon.conversations.bypass.bypass_support import settle
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET as USER, boot_with_bound_owner
from tests.support.golden.app import ALPHA, BETA, golden_daemon as golden_daemon


@pytest.fixture
def booted(golden_daemon, monkeypatch):
    return boot_with_bound_owner(golden_daemon, monkeypatch)


def _ask(app: Any, method: str, **params: Any) -> dict[str, Any]:
    return app.handle(method, {"from": USER, **params}, _trusted_message_origin="ipc")


def _entries(app: Any, mode: str | None = "tail") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    head, = _ask(app, "conversations.list")["conversations"]
    page = _ask(app, "conversations.history", conversationId=head["conversationId"], **({"mode": mode} if mode else {}))
    return head, page["entries"]


def _answered(app: Any) -> dict[str, Any]:
    sent = _ask(app, "message.send", to=[ALPHA], message="question", summary="question", idempotencyKey="k" * 24)
    question, = (row for row in app._inbox.pending_messages(ALPHA) if row.message_id == sent["messageId"])
    body = {"message": "answer", "origin": {"via": "operator", "onBehalfOf": ALPHA}, "replyTo": question.message_id}
    stored = replace(
        question, message_id=reply_message_id(question.message_id), sender=USER, recipient=USER, intent="reply",
        idempotency_key="reply:" + question.message_id, payload=json.dumps(body).encode(), summary="answer",
        created_at_ms=question.created_at_ms + 1,
    )
    assert app._inbox.receive(stored).accepted
    return {"replyMessageId": stored.message_id}


@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("mode", [None, "tail"])
def test_the_answer_is_in_the_same_conversation_and_said_by_the_agent(booted, recorded: bool, mode: str | None) -> None:
    app = booted.app
    reply = _answered(app)
    if recorded:
        settle(booted)
    head, (question, answer) = _entries(app, mode)
    assert head["peer"] == ALPHA and head["messages"] == 2
    assert "author" not in question and question["from"] == USER
    assert (answer["messageId"], answer["message"]) == (reply["replyMessageId"], "answer")
    assert (answer["from"], answer["to"], answer["author"]) == (USER, USER, endpoint_key(ALPHA))


def test_a_deleted_agent_is_still_the_one_who_said_it(booted, monkeypatch) -> None:
    app = booted.app
    _answered(app)
    monkeypatch.setattr(app.agents, "get", lambda *_args, **_kwargs: None)
    _, (_, answer) = _entries(app)
    assert answer["author"] == endpoint_key(ALPHA)


OTHER = "user:u.ou_" + "9" * 32


@pytest.mark.parametrize(("ends", "origin"), [
    ((OTHER, USER), {"via": "operator", "onBehalfOf": ALPHA}),
    ((USER, OTHER), {"via": "operator", "onBehalfOf": ALPHA}),
    ((USER, BETA), {"via": "operator", "onBehalfOf": ALPHA}),
    ((USER, USER), {"via": "adapter", "onBehalfOf": ALPHA}),
    ((USER, USER), {"via": "operator", "onBehalfOf": "agent:someone-else:node-1:alpha"}),
    ((USER, USER), {"via": "operator", "onBehalfOf": OTHER}),
    ((USER, USER), {"via": "operator", "onBehalfOf": 7}),
    ((USER, USER), {"via": "operator"}),
])
def test_what_anyone_else_writes_there_names_nobody(booted, ends: tuple[str, str], origin: dict[str, Any]) -> None:
    app = booted.app
    _answered(app)
    row = next(iter(app._inbox.conversation_messages(USER, _entries(app)[0]["legacyConversationId"], limit=1)))
    message = replace(row, sender=ends[0], recipient=ends[1], payload=json.dumps({"message": "x", "origin": origin}).encode())
    entry = {"kind": "message", "from": ends[0], "to": ends[1], "origin": origin}
    assert name_speaker(app, app._consumer_read_keys(USER), message, dict(entry)) == entry
