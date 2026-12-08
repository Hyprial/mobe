"""A failed platform copy preserves the owner's local message and both record ends."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError, LarkSdkError
from mobe.kernel import ipc_errors
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import recorded, settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET, boot_with_bound_owner, bound_sender as bound_sender,
)
from tests.support.golden.app import ADAPTER, ALPHA, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, fail_chats, install_cell, push_cell

DM = "oc_dm_chat"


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


def test_uid_replay_returns_the_failed_platform_receipt_without_another_push(
    golden_daemon, monkeypatch, bound_sender, failed_push,
):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    agent = app.agents.require("alpha")
    edit_gateway(app, defaultRoute="dm")
    install_cell(app, push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    params = {**session(ALPHA), "message": "flaky push", "summary": "flaky push", "idempotencyKey": "flaky-push"}
    original, replay, calls = _replay_after_failure(
        booted, BOUND_TARGET, lambda: bound_sender(app, params), monkeypatch, failed_push,
    )
    assert replay == original
    [(chat, _, _)] = calls
    assert chat == DM
