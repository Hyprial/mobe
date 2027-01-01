"""Exercise the authenticated block handlers before their public catalog bindings."""

import pytest

from mobe.core.app.application.messaging.inbox_surface import blocks, groups, history
from mobe.kernel import ipc_errors
from tests.daemon.conversations.document.document_support import caller, cell_of, record_daemon
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER, group_daemon, handle, make_group, messages, refused, send,
)
from tests.support.golden.app import ALPHA, BETA, golden_daemon as golden_daemon


def test_group_edit_grant_publish_revoke_unpublish_through_history(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    author = boot.agent_id("alpha")
    sent = send(boot, group, "first", "alpha", key="recap", kind="recap", tags=["old"])
    target = {**boot.caller("alpha"), "conversationId": group, "blockId": sent["messageId"]}

    def change_right(enabled):
        result = blocks.set_member_publish(boot.app, {
            **boot.caller(OWNER), "conversationId": group, "memberId": author, "canPublish": enabled,
        }, trusted_origin="ipc")
        assert result["canPublish"] is enabled
        detail = handle(boot, "conversations.get", OWNER, conversationId=group)
        assert next(m for m in detail["members"] if m["memberId"] == author)["canPublish"] is enabled

    edited = blocks.edit_block(boot.app, {
        **target, "message": "second", "tags": ["release"],
    }, trusted_origin="ipc")
    assert edited["blockId"] == sent["messageId"]
    change_right(True)
    published = blocks.publish_block(boot.app, {**target, "published": True}, trusted_origin="ipc")
    assert published["published"] is True
    change_right(False)
    [row] = messages(boot, group, "beta")
    assert row["blockId"] == sent["messageId"]
    assert row["message"] == "second" and row["tags"] == ["release"]
    assert row["published"] is True and row["publishedBy"] == author
    assert row["publishedAtMs"] == published["publishedAtMs"]
    hidden = blocks.publish_block(boot.app, {**target, "published": False}, trusted_origin="ipc")
    assert hidden["published"] is False
    [row] = messages(boot, group, "beta")
    assert row["message"] == "second" and row["published"] is False
    assert "publishedBy" not in row and "publishedAtMs" not in row
    read, state = groups.read_group_for_blocks(boot.app, group)
    assert state.member(author) is not None
    assert read.overlays.edits[sent["messageId"]].author == author


def test_publish_rejects_a_changed_recap_confirmation(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    operation_key = "P" * 43
    sent = send(boot, group, "first", key=operation_key, kind="recap", tags=["old"])
    target = {
        **boot.caller(OWNER), "conversationId": group, "blockId": sent["messageId"],
        "published": True, "expectedMessage": "first", "expectedTags": ["old"],
        "expectedEditedAtMs": None, "expectedOperationKey": operation_key,
    }
    edited = blocks.edit_block(boot.app, {
        **boot.caller(OWNER), "conversationId": group, "blockId": sent["messageId"],
        "message": "changed", "tags": ["new"],
    }, trusted_origin="ipc")
    error = refused(boot, "feed.blocks.publish", OWNER, **{k: v for k, v in target.items() if k != "from"})
    assert error.code == ipc_errors.INVALID_ARGUMENT
    assert error.data == {"reason": "publish-confirmation-conflict", "field": "message"}
    assert messages(boot, group)[0]["published"] is False

    current = {
        **target, "expectedMessage": "changed", "expectedTags": ["new"],
        "expectedEditedAtMs": edited["editedAtMs"],
    }
    published = blocks.publish_block(boot.app, current, trusted_origin="ipc")
    assert published["published"] is True


@pytest.mark.parametrize(
    ("field", "edit", "expected_patch"),
    [
        ("tags", {"message": "first", "tags": ["new"]}, {"expectedTags": ["old"]}),
        ("editedAtMs", {"message": "changed", "tags": ["old"]}, {"expectedMessage": "changed"}),
        ("operationKey", {}, {"expectedOperationKey": "Q" * 43}),
    ],
)
def test_publish_reports_each_non_text_confirmation_conflict(
    golden_daemon, monkeypatch, field, edit, expected_patch,
):
    boot = group_daemon(golden_daemon, monkeypatch)
    group = make_group(boot)
    operation_key = "P" * 43
    sent = send(boot, group, "first", key=operation_key, kind="recap", tags=["old"])
    if edit:
        blocks.edit_block(
            boot.app,
            {
                **boot.caller(OWNER), "conversationId": group, "blockId": sent["messageId"], **edit,
            },
            trusted_origin="ipc",
        )
    target = {
        **boot.caller(OWNER), "conversationId": group, "blockId": sent["messageId"],
        "published": True, "expectedMessage": "first", "expectedTags": ["old"],
        "expectedEditedAtMs": None, "expectedOperationKey": operation_key, **expected_patch,
    }
    error = refused(boot, "feed.blocks.publish", OWNER, **{k: v for k, v in target.items() if k != "from"})
    assert error.code == ipc_errors.INVALID_ARGUMENT
    assert error.data == {"reason": "publish-confirmation-conflict", "field": field}
    assert messages(boot, group)[0]["published"] is False


def test_direct_edit_uses_queue_and_recorded_sources(golden_daemon, monkeypatch):
    boot = record_daemon(golden_daemon, monkeypatch)
    mid = boot.send(ALPHA, BETA, "review", "direct")
    cell = cell_of(ALPHA, BETA, "review")
    target = {**caller(ALPHA), "conversationId": cell, "blockId": mid}
    blocks.edit_block(boot.app, {**target, "message": "edited pending"}, trusted_origin="ipc")
    assert boot.history(BETA, cell)["entries"][0]["message"] == "edited pending"
    boot.settle()
    boot.forget(mid)
    blocks.edit_block(boot.app, {**target, "message": "edited recorded"}, trusted_origin="ipc")
    [row] = boot.history(BETA, cell)["entries"]
    assert row["message"] == "edited recorded" and row["messageId"] == mid
    read, pending = history.direct_block_sources(boot.app, cell, ALPHA)
    assert not pending and {entry.message_id for entry in read.entries} == {mid}
