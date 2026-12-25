"""Nobody writes in an Agent's name (#2992); looking at an Agent's record stays.

Reading a body and listing with ``fetched`` count as writes: they mark the
message as fetched and tell its sender so.

Each refused call is also made without the parameter and succeeds, so the
refusal is about the parameter and nothing else.
"""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from tests.daemon.delivery.message.test_authenticated_message_sender import (
    ACTOR_NAME,
    OWNER,
    _actor,
    _reader,
    isolated_app as isolated_app,
)

USER = f"user:{OWNER}"


def _for_user(app) -> str:
    message = InboxMessage(
        message_id="for-the-user", conversation_id="conversation-user", sender=_actor(app), recipient=USER,
        payload=b'{"message":"please answer"}', intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
    )
    assert app._inbox.receive(message).accepted
    return message.message_id


CALLS = {
    "message.send": lambda app: {"to": [_reader(app)], "summary": "s", "message": "m"},
    "message.reply": lambda app: {"messageId": _for_user(app), "summary": "s", "message": "m"},
    "message.ack": lambda app: {"messageId": _for_user(app)},
    "message.read_body": lambda app: {"messageId": _for_user(app)},
    "message.pending.list": lambda app: {"fetched": _for_user(app) != ""},
}


@pytest.mark.parametrize("claimed", [ACTOR_NAME, "", None], ids=["agent", "empty", "null"])
@pytest.mark.parametrize("method", CALLS)
def test_a_write_in_an_agents_name_is_refused_in_plain_words(isolated_app, method, claimed) -> None:
    app = isolated_app
    params = {"from": USER, **CALLS[method](app)}
    waiting = [m.message_id for m in app._inbox.pending_messages(USER)]

    with pytest.raises(DaemonRequestError) as refused:
        app.handle(method, {**params, "onBehalfOf": claimed}, _trusted_message_origin="ipc")

    assert refused.value.code == "INVALID_ARGUMENT"
    for words in (method, "--on-behalf-of", "--from user:<owner>", "its own session"):
        assert words in str(refused.value)
    assert [m.message_id for m in app._inbox.pending_messages(USER)] == waiting
    assert not any(app._inbox.has_fetched(message_id) for message_id in waiting)
    assert not app._inbox.pending_messages(_reader(app))

    assert app.handle(method, params, _trusted_message_origin="ipc")["ok"] is True


def test_a_message_stored_in_an_agents_name_stays_readable(isolated_app) -> None:
    app = isolated_app
    origin = {"via": "operator", "onBehalfOf": _actor(app)}
    payload = json.dumps({"message": "written before the rule", "origin": origin}).encode()
    assert app._inbox.receive(InboxMessage(
        message_id="old", conversation_id="conversation-old", sender=USER, recipient=_reader(app),
        payload=payload, intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
    )).accepted
    view = {"from": USER, "onBehalfOf": _reader(app)}

    [row] = app.handle("message.query", {"actor": _reader(app), "view": "inbox"}, _trusted_message_origin="ipc")["entries"]
    [head] = app.handle("conversations.list", view, _trusted_message_origin="ipc")["conversations"]
    [entry] = app.handle(
        "conversations.history", {**view, "conversationId": head["conversationId"]}, _trusted_message_origin="ipc",
    )["entries"]

    assert (row["from"], row["origin"]) == (USER, origin)
    assert row["message"] == "written before the rule"
    assert app._inbox.has_fetched("old") is False
    assert (entry["message"], entry["origin"]) == ("written before the rule", origin)
