"""Real GoldenDaemon + LocalOrgFs integration tests via app.handle for feed.blocks.*."""

from __future__ import annotations

import json
from typing import Any

import pytest

from mobe.core.domain.messaging.interface import block_path, read_blocks
from mobe.kernel import ipc_errors
from tests.daemon.conversations.document.document_support import caller, cell_of, record_daemon
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    group_daemon,
    handle,
    make_group,
    refused,
    send,
)
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import ALPHA, golden_daemon as golden_daemon


def _space_of(booted: Any) -> str:
    placement = booted.app._conversation_placement
    space = placement.write_space(placement.authority())
    assert space is not None
    return space


def test_real_local_orgfs_feed_blocks_end_to_end_via_app_handle(
    golden_daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha", "beta"), title="Architecture Sync")
    alpha_id, beta_id = booted.agent_id("alpha"), booted.agent_id("beta")

    booted.advance(100)
    recap = send(booted, group, "Initial release recap", "alpha", key="recap-e2e-1", kind="recap", tags=["release"])
    block_id = recap["messageId"]
    booted.advance(100)
    reply_msg = send(booted, group, "Looks solid, shipping tonight", "beta", key="reply-e2e-1", replyTo=block_id, mentions=[OWNER])
    booted.advance(100)

    assert handle(booted, "feed.blocks.list")["items"] == []
    assert refused(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=block_id, published=True).code == ipc_errors.CALLER_NOT_AUTHORIZED

    handle(booted, "conversations.members.publish.set", OWNER, conversationId=group, memberId=alpha_id, canPublish=True)
    pub = handle(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=block_id, published=True)
    assert pub["published"] is True and pub["publishedBy"]["id"] == alpha_id

    listed = handle(booted, "feed.blocks.list")
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["conversationId"] == group and item["blockId"] == block_id
    assert item["ref"] == f"mobe://feed/{group}/{block_id}"
    assert item["conversationKind"] == "group" and item["conversationTitle"] == "Architecture Sync"
    assert item["author"]["id"] == alpha_id and item["publishedBy"]["id"] == alpha_id
    assert item["message"] == "Initial release recap" and item["tags"] == ["release"]
    assert item["canUnpublish"] is True and item["replyCount"] == 1 and item["unread"] is True
    assert handle(booted, "feed.blocks.get", "alpha", conversationId=group, blockId=block_id)["item"]["canUnpublish"] is True
    assert handle(booted, "feed.blocks.get", "beta", conversationId=group, blockId=block_id)["item"]["canUnpublish"] is False

    assert handle(booted, "feed.blocks.ref.resolve", OWNER, ref=item["ref"]) == {
        "conversationId": group, "blockId": block_id, "org": None,
    }
    assert [r["messageId"] for r in handle(booted, "feed.blocks.replies.list", OWNER, conversationId=group, blockId=block_id)["replies"]] == [reply_msg["messageId"]]
    assert [r["messageId"] for r in handle(booted, "feed.blocks.related.list", OWNER)["items"]] == [reply_msg["messageId"]]

    assert handle(booted, "feed.blocks.like.set", OWNER, conversationId=group, blockId=block_id, liked=True) == {
        "conversationId": group, "blockId": block_id, "liked": True, "likeCount": 1,
    }
    assert handle(booted, "feed.blocks.like.set", "alpha", conversationId=group, blockId=block_id, liked=True)["likeCount"] == 2

    assert handle(booted, "feed.blocks.save.set", OWNER, conversationId=group, blockId=block_id, saved=True) == {
        "conversationId": group, "blockId": block_id, "saved": True,
    }
    assert len(handle(booted, "feed.blocks.list", OWNER, list="saved")["items"]) == 1
    assert handle(booted, "feed.blocks.list", "alpha", list="saved")["items"] == []

    assert handle(booted, "feed.blocks.read", OWNER, items=[{"conversationId": group, "blockId": block_id}]) == {
        "cleared": [{"conversationId": group, "blockId": block_id}],
    }
    assert handle(booted, "feed.blocks.status", OWNER) == {"relatedUnread": 1, "hasUnreadPosts": False}
    assert handle(booted, "feed.blocks.status", "alpha")["hasUnreadPosts"] is True

    booted.advance(200)
    assert refused(
        booted, "conversations.block.edit", "alpha", conversationId=group, blockId=block_id,
        message="Edited release recap", tags=["release", "verified"],
    ).code == ipc_errors.CALLER_NOT_AUTHORIZED
    unchanged = handle(booted, "feed.blocks.get", OWNER, conversationId=group, blockId=block_id)["item"]
    assert unchanged["message"] == item["message"] and unchanged["tags"] == item["tags"]
    assert unchanged["likeCount"] == 2 and unchanged["saved"] is True and unchanged["unread"] is False
    handle(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=block_id, published=False)
    handle(booted, "conversations.block.edit", "alpha", conversationId=group, blockId=block_id, message="Edited release recap", tags=["release", "verified"])
    handle(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=block_id, published=True)
    edited = handle(booted, "feed.blocks.get", OWNER, conversationId=group, blockId=block_id)["item"]
    assert edited["message"] == "Edited release recap" and edited["tags"] == ["release", "verified"]
    assert edited["editedAtMs"] is not None and edited["unread"] is False
    assert edited["likeCount"] == 2 and edited["saved"] is True

    booted.advance(100)
    handle(booted, "conversations.members.remove", OWNER, conversationId=group, memberId=beta_id, idempotencyKey="drop-beta-live")
    assert handle(booted, "feed.blocks.list", "beta")["items"] == []
    assert refused(booted, "feed.blocks.get", "beta", conversationId=group, blockId=block_id).code == ipc_errors.CONVERSATION_NOT_MEMBER

    handle(booted, "conversations.members.publish.set", OWNER, conversationId=group, memberId=alpha_id, canPublish=False)
    assert handle(booted, "feed.blocks.get", "alpha", conversationId=group, blockId=block_id)["item"]["canUnpublish"] is True
    handle(booted, "feed.blocks.publish", "alpha", conversationId=group, blockId=block_id, published=False)
    assert handle(booted, "feed.blocks.list", OWNER)["items"] == []
    assert refused(booted, "feed.blocks.get", OWNER, conversationId=group, blockId=block_id).code == ipc_errors.BLOCK_NOT_FOUND

    space = _space_of(booted)
    stored_blocks = read_blocks(booted.fs, space, group)
    assert block_id in stored_blocks and f"reaction:like:{block_id}:{OWNER}" in stored_blocks
    assert f"reaction:like:{block_id}:{alpha_id}" in stored_blocks
    all_paths = {entry.path for entry in booted.fs.listdir(space, "", recursive=True)}
    assert not any(p == "feed" or p.startswith("feed/") for p in all_paths)
    assert block_path(group) in all_paths and "personal/block-state.blocks" in all_paths

    booted.app._conversation_placement.close()
    assert refused(booted, "feed.blocks.save.set", OWNER, conversationId=group, blockId=block_id, saved=False).code == ipc_errors.DAEMON_UNAVAILABLE


def test_direct_can_unpublish_and_private_save_conflict_rechecks_acl_via_app_handle(
    golden_daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    direct = record_daemon(golden_daemon, monkeypatch)
    pin_owner(direct.app, monkeypatch)
    initial = direct.app.handle("message.send", {
        "from": BOUND_TARGET, "to": [ALPHA], "summary": "memo", "message": "Owner note",
        "kind": "recap", "conversationId": "design", "idempotencyKey": "dir-owner-1",
    })
    sent = direct.app.handle("message.send", {
        **caller(ALPHA), "to": [BOUND_TARGET], "summary": "memo", "message": "Direct recap",
        "kind": "recap", "tags": ["design"], "conversationId": "design", "idempotencyKey": "dir-recap-1",
    }, _trusted_message_origin="ipc")
    cell = cell_of(ALPHA, BOUND_TARGET, "design")
    direct.settle()
    alpha_id = direct.app.agents.require("alpha").agent_id
    direct.app.handle("conversations.members.publish.set", {
        "from": BOUND_TARGET, "conversationId": cell, "memberId": alpha_id, "canPublish": True,
    }, _trusted_message_origin="ipc")
    direct.app.handle("feed.blocks.publish", {
        **caller(ALPHA), "conversationId": cell, "blockId": sent["messageId"], "published": True,
    }, _trusted_message_origin="ipc")
    assert direct.app.handle("feed.blocks.get", {
        **caller(ALPHA), "conversationId": cell, "blockId": sent["messageId"],
    }, _trusted_message_origin="ipc")["item"]["canUnpublish"] is True
    direct.app.handle("feed.blocks.publish", {
        "from": BOUND_TARGET, "conversationId": cell, "blockId": initial["messageId"], "published": True,
    }, _trusted_message_origin="ipc")
    assert direct.app.handle("feed.blocks.get", {
        **caller(ALPHA), "conversationId": cell, "blockId": initial["messageId"],
    }, _trusted_message_origin="ipc")["item"]["canUnpublish"] is False

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted, ("alpha", "beta"), title="Authority Check")
    beta_id = booted.agent_id("beta")
    booted.advance(100)
    block_id = send(booted, group, "Recap", "alpha", key="auth-r1", kind="recap")["messageId"]
    handle(booted, "feed.blocks.publish", OWNER, conversationId=group, blockId=block_id, published=True)
    handle(booted, "feed.blocks.save.set", OWNER, conversationId=group, blockId=block_id, saved=True)

    real_write = booted.fs.inner.write_text
    injected = {"done": False}

    def conflict_and_revoke(space: str, path: str, content: str, **kwargs: Any) -> str:
        if path == "personal/block-state.blocks" and not injected["done"]:
            injected["done"] = True
            handle(booted, "conversations.members.remove", OWNER, conversationId=group, memberId=beta_id, idempotencyKey="revoke-mid-save")
            snap = booted.fs.inner.read_text_snapshot(space, path)
            bumped = json.dumps({**json.loads(snap.content), "concurrent": "1"}, sort_keys=True, separators=(",", ":"))
            real_write(space, path, bumped, blocks=True, expect_version=snap.version)
        return real_write(space, path, content, **kwargs)

    monkeypatch.setattr(booted.fs.inner, "write_text", conflict_and_revoke)
    assert refused(booted, "feed.blocks.save.set", "beta", conversationId=group, blockId=block_id, saved=True).code == ipc_errors.CONVERSATION_NOT_MEMBER
    stored = json.loads(booted.fs.read_text(_space_of(booted), "personal/block-state.blocks")[0])
    assert f"save:{beta_id}:{group}:{block_id}" not in stored
