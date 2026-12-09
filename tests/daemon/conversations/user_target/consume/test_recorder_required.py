"""What happens to a received owner row while the recorder or its body is unavailable."""

import pytest

from mobe.core.domain.messaging.inbox import DEFAULT_HOLD_TTL_MS
from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkSdkError
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import HOUR_MS, send, session
from tests.daemon.conversations.bypass.bypass_support import settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, bound_sender as bound_sender,
)
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent, edit_gateway, fail_chats, install_cell, push_cell, user_agent_cell


PUBLIC_RECIPIENT = BOUND_TARGET


@pytest.fixture(params=["absent", "closed"])
def without_recorder(golden_daemon, monkeypatch, request):
    if request.param == "closed":
        daemon = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True).daemon
        daemon.app._conversation_recorder_closed = True
    else:
        daemon = golden_daemon(bound_owner=True, user_agent=True)
        assert getattr(daemon.app, "_conversation_recorder", None) is None
    bind_user_agent(daemon.app, ADAPTER)
    return daemon


def _expect_refusal(submit, daemon):
    with pytest.raises(DaemonRequestError) as refused:
        submit()
    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not daemon.app._inbox.pending_messages(BOUND_TARGET)
    assert not daemon.app._inbox.pending_messages(OWNER_USER)
    assert not daemon.gateway.calls and not daemon.user_delivery.requests


@pytest.mark.parametrize("has_route", [True, False], ids=["named-adapter", "no-adapter"])
def test_unavailable_recorder_on_a_retained_installation(without_recorder, has_route):
    daemon = without_recorder
    if not has_route:
        install_cell(daemon.app, user_agent_cell(daemon.app, {}))
    if not has_route or PUBLIC_RECIPIENT != OWNER_USER:
        _expect_refusal(lambda: send(daemon.app, ALPHA, OWNER_USER, "no-recorder"), daemon)
        return
    answer = send(daemon.app, ALPHA, OWNER_USER, "no-recorder")
    delivery, = answer["deliveries"]
    assert (delivery["queued"], delivery["via"]) == (False, "user-agent")
    assert "pushed" not in delivery and "receiverAdapter" not in delivery
    assert stored(daemon.app, delivery["messageId"]) == {}
    assert [call[0] for call in daemon.gateway.calls] == ["oc_dm_chat"]
    assert not daemon.user_delivery.requests
    assert daemon.app.handle("targets", {"kind": "user"})["targets"] == []


def test_an_unreadable_cell_cannot_route_an_old_address(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    booted.app._cell_runtime_closed = True
    with pytest.raises(DaemonRequestError) as refused:
        send(booted.app, ALPHA, OWNER_USER, "gone-cells")
    expected = ipc_errors.USER_DELIVERY_UNAVAILABLE if PUBLIC_RECIPIENT == OWNER_USER else ipc_errors.TARGET_UNRESOLVED
    assert refused.value.code == expected


@pytest.mark.parametrize(("target", "redacted", "reposts"), [(BOUND_TARGET, False, False), (BOUND_TARGET, True, False), (OWNER_USER, True, True)])
@pytest.mark.parametrize("lost_first_reply", [False, True])
def test_recording_and_same_operation_replay(
    golden_daemon, monkeypatch, bound_sender, target, redacted, reposts, lost_first_reply,
):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    agent = app.agents.require("alpha")
    edit_gateway(app, defaultRoute="dm")
    install_cell(app, push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    params = {**session(ALPHA), "summary": "recorder", "message": "recorder", "idempotencyKey": "recorder"}

    def submit():
        if target == BOUND_TARGET:
            return bound_sender(app, params)["deliveries"][0]
        return app.handle("message.send", {**params, "to": [target]})["deliveries"][0]

    retired = target == OWNER_USER and PUBLIC_RECIPIENT != OWNER_USER
    with monkeypatch.context() as sending:
        if lost_first_reply:
            fail_chats(booted.daemon.gateway, sending, {"oc_dm_chat": LarkSdkError("returned no message id")})
        if retired:
            _expect_refusal(submit, booted.daemon)
        else:
            first = submit()
    if retired:
        _expect_refusal(submit, booted.daemon)
        return
    mid = first["messageId"]
    assert first["pushed"] is (not lost_first_reply)
    if lost_first_reply:
        assert first["pushCode"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    if redacted:
        monkeypatch.setattr(booted.recorder, "_redact", lambda row: None if row.message.message_id == mid else row)
    settle(booted)

    def pending():
        return [row.message_id for row in app._inbox.pending_messages(target)]

    assert pending() == ([mid] if redacted and (not reposts or lost_first_reply) else [])
    if lost_first_reply:
        replay = submit()
        assert replay["messageId"] == mid and replay["pushed"] is reposts
        if not reposts:
            assert replay == first
        settle(booted)
    held = redacted and not reposts
    assert pending() == ([mid] if held else [])
    if not held:
        booted.daemon.clock.advance(DEFAULT_HOLD_TTL_MS + HOUR_MS)
        pruned = app._inbox.prune_inbox(now_ms=booted.daemon.clock.ms())
        assert mid not in {item.message_id for item in pruned}


def test_bound_uid_keeps_the_original_message_until_a_recorder_can_ack_it(without_recorder, bound_sender):
    daemon = without_recorder
    app = daemon.app
    params = {**session(ALPHA), "summary": "recorder offline", "message": "keep this message",
              "idempotencyKey": "recorder-offline"}
    first = bound_sender(app, params)
    delivery, = first["deliveries"]
    assert delivery["accepted"] and delivery["target"] == BOUND_TARGET
    assert not delivery["pushed"]
    assert bound_sender(app, params)["deliveries"] == [delivery]
    assert [row.message_id for row in app._inbox.pending_messages(BOUND_TARGET)] == [first["messageId"]]
    assert set(stored(app, first["messageId"])) == {"inbox", "sender_copies"}
    assert not daemon.gateway.calls and not daemon.user_delivery.requests
