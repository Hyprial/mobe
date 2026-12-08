"""A failed platform copy preserves the owner's local message and both record ends."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError, LarkSdkError
from mobe.core.app.application.messaging.inbox_surface.send_targets import user as user_target
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import send, session
from tests.daemon.conversations.bypass.bypass_support import recorded, settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, bound_sender as bound_sender,
)
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent, edit_gateway, fail_chats, install_cell, push_cell

DM = "oc_dm_chat"
PUBLIC_RECIPIENT = OWNER_USER


def _expect_refusal(submit, daemon):
    with pytest.raises(DaemonRequestError) as refused:
        submit()
    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not daemon.app._inbox.pending_messages(OWNER_USER) and not daemon.app._inbox.pending_messages(BOUND_TARGET)
    assert not daemon.gateway.calls and not daemon.user_delivery.requests


@pytest.fixture(params=[
    (LarkSdkError("returned no message id"), ipc_errors.SUBMIT_OUTCOME_UNKNOWN),
    (LarkApiError("send message", 230002, "bot not in chat"), ipc_errors.USER_DELIVERY_FAILED),
], ids=["unknown", "refused"])
def failed_push(request):
    return request.param


def _replay_after_failure(booted, target, submit, monkeypatch, failed_push):
    failure, code = failed_push
    app = booted.app
    gateway = booted.daemon.gateway
    with monkeypatch.context() as failing:
        fail_chats(gateway, failing, {DM: failure})
        [original] = submit()["deliveries"]
    assert (original["target"], original["accepted"], original["pushed"], original["pushCode"]) == (
        target, True, False, code,
    )
    mid = original["messageId"]
    assert [row.message_id for row in app._inbox.pending_messages(target)] == [mid]
    assert set(stored(app, mid)) == {"inbox", "sender_copies"}
    [replay] = submit()["deliveries"]
    assert replay["messageId"] == mid
    assert [row.message_id for row in app._inbox.pending_messages(target)] == [mid]
    settle(booted)
    assert [line["messageId"] for line in recorded(app)].count(mid) == 2
    return original, replay, gateway.calls


@pytest.mark.parametrize(("target", "post_count"), [(OWNER_USER, 2), (BOUND_TARGET, 1)])
def test_replay_after_a_failed_platform_post(golden_daemon, monkeypatch, bound_sender, failed_push, target, post_count):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    agent = app.agents.require("alpha")
    edit_gateway(app, defaultRoute="dm")
    install_cell(app, push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    params = {**session(ALPHA), "message": "flaky push", "summary": "flaky push", "idempotencyKey": "flaky-push"}

    def submit():
        if target == BOUND_TARGET:
            return bound_sender(app, params)
        return app.handle("message.send", {**params, "to": [target]})

    if target == OWNER_USER and PUBLIC_RECIPIENT != OWNER_USER:
        with monkeypatch.context() as failing:
            fail_chats(booted.daemon.gateway, failing, {DM: failed_push[0]})
            _expect_refusal(submit, booted.daemon)
        _expect_refusal(submit, booted.daemon)
        return

    original, replay, calls = _replay_after_failure(booted, target, submit, monkeypatch, failed_push)
    assert [chat for chat, _, _ in calls] == [DM] * post_count
    assert len({key for _, _, key in calls}) == 1
    assert replay["pushed"] is (post_count > 1)
    if post_count == 1:
        assert replay == original


@pytest.mark.parametrize("retained", [True, False], ids=["retained-agent", "no-agent"])
def test_an_exception_reading_the_user_agent_cell_answers_unavailable(
    golden_daemon, monkeypatch, retained
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=retained)
    app = booted.app
    if retained:
        bind_user_agent(app, ADAPTER)

    def broken(*args):
        raise RuntimeError("cell index is gone")

    if not retained:
        _expect_refusal(lambda: send(app, ALPHA, OWNER_USER, "broken-cell"), booted.daemon)
        return

    monkeypatch.setattr(user_target, "_user_agent_cell", broken)
    [delivery] = send(app, ALPHA, OWNER_USER, "broken-cell")["deliveries"]

    assert (delivery["accepted"], delivery["pushed"], delivery["pushCode"]) == (
        True, False, ipc_errors.USER_DELIVERY_UNAVAILABLE,
    )
    assert [row.message_id for row in app._inbox.pending_messages(OWNER_USER)] == [delivery["messageId"]]
    assert booted.daemon.gateway.calls == []
    [record] = booted.logs.named("send.user_push")
    assert (record["pushSkipped"], record["errorType"]) == ("cell-unavailable", "RuntimeError")
