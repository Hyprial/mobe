"""Nobody writes in an Agent's name (#2992); looking at an Agent's record stays.

Reading a body and listing with ``fetched`` count as writes: they mark the
message as fetched and tell its sender so.

The Agent then makes each refused call from its own session and it succeeds, so
the call itself is fine and only acting for the Agent is refused.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import ipc_errors
from tests.daemon.delivery.message.history_support import _HistoryHarness, harness as harness
from tests.daemon.delivery.message.test_authenticated_message_sender import (
    ACTOR_NAME,
    OWNER,
    SESSION,
    _actor,
    _reader,
    isolated_app as isolated_app,
)

USER = f"user:{OWNER}"


def _for_agent(app) -> str:
    message = InboxMessage(
        message_id="for-the-agent", conversation_id="conversation-agent", sender=_reader(app), recipient=_actor(app),
        payload=b'{"message":"please answer"}', intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
    )
    assert app._inbox.receive(message).accepted
    return message.message_id


CALLS = {
    "message.send": lambda app: {"to": [_reader(app)], "summary": "s", "message": "m"},
    "message.reply": lambda app: {"messageId": _for_agent(app), "summary": "s", "message": "m"},
    "message.ack": lambda app: {"messageId": _for_agent(app)},
    "message.read_body": lambda app: {"messageId": _for_agent(app)},
    "message.pending.list": lambda app: {"fetched": _for_agent(app) != ""},
}


@pytest.mark.parametrize("claimed", [ACTOR_NAME, "", None], ids=["agent", "empty", "null"])
@pytest.mark.parametrize("method", CALLS)
def test_a_write_in_an_agents_name_is_refused_in_plain_words(isolated_app, method, claimed) -> None:
    app = isolated_app
    params = CALLS[method](app)
    own = {"from": _actor(app), "sessionRef": SESSION}
    waiting = [m.message_id for m in app._inbox.pending_messages(_actor(app))]

    for caller in ({"from": USER}, own):
        with pytest.raises(DaemonRequestError) as refused:
            app.handle(method, {**caller, **params, "onBehalfOf": claimed}, _trusted_message_origin="ipc")

        assert refused.value.code == "INVALID_ARGUMENT"
        for words in (method, "--on-behalf-of", "--from user:<owner>", "its own session"):
            assert words in str(refused.value)
    assert [m.message_id for m in app._inbox.pending_messages(_actor(app))] == waiting
    assert not any(app._inbox.has_fetched(message_id) for message_id in waiting)
    assert not app._inbox.pending_messages(_reader(app))

    assert app.handle(method, {**own, **params}, _trusted_message_origin="ipc")["ok"] is True


VIEWS = {"conversations.history", "conversations.list", "message.status"}


def test_exactly_the_three_views_declare_the_parameter() -> None:
    declaring = {name for name in METHOD_REGISTRY.names
                 if "onBehalfOf" in METHOD_REGISTRY.get(name).spec.params_schema.get("properties", {})}
    assert declaring == VIEWS


def test_every_other_method_refuses_the_parameter_before_doing_anything() -> None:
    """Every registered method, so one added later is covered without a new line here."""

    ran = []

    def reached(app, params, *, trusted_message_origin=None):
        ran.append(params)

    registry = MethodRegistry.from_bindings(
        replace(METHOD_REGISTRY.get(name), preauthorize=reached, handler=reached) for name in METHOD_REGISTRY.names
    )
    others = [name for name in registry.names if name not in VIEWS]
    assert len(others) == len(METHOD_REGISTRY) - len(VIEWS)
    for method in others:
        with pytest.raises(DaemonRequestError, match="nobody can act in an Agent's name") as refused:
            registry.invoke(object(), method, {"onBehalfOf": ACTOR_NAME}, trusted_message_origin="ipc")
        assert refused.value.code == ipc_errors.INVALID_ARGUMENT, method
    assert ran == []

    with pytest.raises(DaemonRequestError):
        registry.invoke(object(), "outbox.prune", {}, trusted_message_origin="ipc")
    assert ran == [{}, {}], "the stand-ins are what a call without the parameter reaches"


def test_the_subscription_stream_takes_no_such_parameter() -> None:
    """It is opened beside the registry's dispatcher; its closed parameters refuse the field."""

    from mobe.core.app.application.messaging.subscription import subscription_params

    params = {"from": USER}
    assert subscription_params(params)[0] == USER
    with pytest.raises(DaemonRequestError) as refused:
        subscription_params({**params, "onBehalfOf": ACTOR_NAME})
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT


def test_a_message_stored_in_an_agents_name_stays_readable(harness: _HistoryHarness) -> None:
    app, actor, reader = harness.app, harness.actor, harness.reader
    origin = {"via": "operator", "onBehalfOf": actor}
    payload = json.dumps({"message": "written before the rule", "origin": origin}).encode()
    assert app._inbox.receive(InboxMessage(
        message_id="old", conversation_id="conversation-old", sender=USER, recipient=reader,
        payload=payload, intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1,
    )).accepted
    view = {"from": USER, "onBehalfOf": reader}

    [row] = app.handle("message.query", {"actor": reader, "view": "inbox"})["entries"]
    [head] = app.handle("conversations.list", view, _trusted_message_origin="ipc")["conversations"]
    [entry] = app.handle(
        "conversations.history", {**view, "conversationId": head["conversationId"]}, _trusted_message_origin="ipc",
    )["entries"]

    assert (row["from"], row["origin"]) == (USER, origin)
    assert row["message"] == "written before the rule"
    [state] = app.handle("message.status", {**view, "messageId": "old"}, _trusted_message_origin="ipc")["records"]
    assert (state["messageId"], state["sender"]) == ("old", USER)
    assert app._inbox.has_fetched("old") is False
    assert (entry["message"], entry["origin"]) == ("written before the rule", origin)
