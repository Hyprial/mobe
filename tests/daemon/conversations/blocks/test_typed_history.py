"""Recaps are authored message blocks on the existing group and direct post paths."""

import pytest

from tests.daemon.conversations.document.document_support import caller, cell_of, record_daemon
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER, group_daemon, make_group, messages, refused, send, send_params,
)
from tests.support.golden.app import ALPHA, BETA, golden_daemon as golden_daemon


@pytest.mark.parametrize("who", [OWNER, "alpha"])
def test_recap_uses_the_posting_member_and_one_history_entry(golden_daemon, monkeypatch, who):
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    fields = {"key": "recap-1", "kind": "recap", "tags": ["review"]}
    answer = send(booted, group, "Friday", who, **fields)
    assert send(booted, group, "Friday", who, **fields)["messageId"] == answer["messageId"]
    [block] = messages(booted, group)
    assert block["kind"] == "recap"
    assert block["messageClass"] == "interaction"
    assert block["message"] == "Friday"
    assert block["tags"] == ["review"]
    assert block["blockId"] == block["messageId"] == answer["messageId"]
    assert block["author"] == (OWNER if who == OWNER else booted.agent_id(who))
    assert block["published"] is False


def test_recap_requires_the_same_membership_and_does_not_allow_wrong_tags(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    assert refused(booted, "message.send", "gamma", **send_params(
        group, "not my group", "denied", kind="recap")).code == "CONVERSATION_NOT_MEMBER"
    assert refused(booted, "message.send", OWNER, **send_params(
        group, "plain", "denied-tags", tags=["test"])).code == "INVALID_ARGUMENT"
    assert messages(booted, group) == []


def test_direct_recap_survives_recording_and_release(golden_daemon, monkeypatch):
    booted = record_daemon(golden_daemon, monkeypatch)
    group = "design"
    answer = booted.app.handle("message.send", {
        **caller(ALPHA), "to": [BETA], "summary": "memo", "message": "Friday", "kind": "recap",
        "tags": ["review"], "conversationId": group, "idempotencyKey": "alice-post",
    })
    cell = cell_of(ALPHA, BETA, group)
    [block] = booted.history(BETA, cell)["entries"]
    assert block["kind"] == "recap"
    assert block["messageClass"] == "interaction"
    assert block["author"] == ALPHA
    assert block["blockId"] == answer["messageId"]
    assert block["tags"] == ["review"]
    booted.settle()
    booted.forget(answer["messageId"])
    assert booted.history(BETA, cell)["entries"] == [block]


def test_edit_identity_comes_from_the_authenticated_caller(golden_daemon, monkeypatch):
    from inspect import signature

    from mobe.core.app.application.messaging.inbox_surface import blocks
    from mobe.kernel import DaemonRequestError, ipc_errors

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    posted = send(booted, group, "original", "alpha", key="author", kind="recap")
    params = {
        **booted.caller("beta"), "conversationId": group, "blockId": posted["messageId"],
        "message": "changed", "agent_uri": booted.address("alpha"),
    }
    with pytest.raises(DaemonRequestError) as denied:
        blocks.edit_block(booted.app, params, trusted_origin="ipc")
    assert denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert messages(booted, group)[0]["message"] == "original"
    for name in blocks.__all__:
        if name.startswith("edit"):
            assert "agent_uri" not in signature(getattr(blocks, name)).parameters
