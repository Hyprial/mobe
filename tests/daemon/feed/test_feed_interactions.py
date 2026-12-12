"""Tests for feed likes, saves, reads, replies, related events, and status."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.messaging.feed import (
    FeedService,
    OrgFsBlockMapPort,
    OrgFsPersonalStatePort,
)
from mobe.core.domain.messaging.interface import block_path, read_blocks
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    DIRECT_ID,
    DIRECT_RECAP_ID,
    GROUP_ID,
    HIDDEN_GROUP_ID,
    HIDDEN_RECAP_ID,
    MENTION_MSG_ID,
    ORG_DEV,
    ORG_EMPTY,
    OWNER_ID,
    RECAP_PUB_ID,
    REPLY_1_ID,
    REPLY_2_ID,
    SELF_REPLY_ID,
    WORKER_ID,
    build_demo_app,
)


def _wired_app():
    app, fs, space = build_demo_app()
    app._feed_service = FeedService(
        app,
        blocks_port=OrgFsBlockMapPort(fs_fn=lambda: fs, space_fn=lambda _cid: space),
        personal_port=OrgFsPersonalStatePort(fs_fn=lambda: fs, space_fn=lambda _v: space),
    )
    return app, fs, space


def _call(app, op: str, who: str = OWNER_ID, **params):
    return app._ipc_feed_request(f"feed.blocks.{op}", {"from": who, **params})


def test_like_writes_independent_reaction_key_in_conversation_blocks_and_never_creates_missing_file() -> None:
    app, fs, space = _wired_app()
    before_raw = read_blocks(fs, space, GROUP_ID)[RECAP_PUB_ID]

    assert _call(app, "like.set", conversationId=GROUP_ID, blockId=RECAP_PUB_ID, liked=True) == {
        "conversationId": GROUP_ID, "blockId": RECAP_PUB_ID, "liked": True, "likeCount": 1,
    }
    assert _call(app, "like.set", WORKER_ID, conversationId=GROUP_ID, blockId=RECAP_PUB_ID, liked=True)["likeCount"] == 2

    after_doc = read_blocks(fs, space, GROUP_ID)
    assert after_doc[RECAP_PUB_ID] == before_raw
    assert f"reaction:like:{RECAP_PUB_ID}:{OWNER_ID}" in after_doc
    assert f"reaction:like:{RECAP_PUB_ID}:{WORKER_ID}" in after_doc
    assert [(i["conversationId"], i["blockId"], i["likeCount"], i["liked"]) for i in _call(app, "list", list="liked")["items"]] == [
        (GROUP_ID, RECAP_PUB_ID, 2, True),
    ]

    unliked = _call(app, "like.set", conversationId=GROUP_ID, blockId=RECAP_PUB_ID, liked=False)
    assert unliked["liked"] is False and unliked["likeCount"] == 1
    assert read_blocks(fs, space, GROUP_ID)[RECAP_PUB_ID] == before_raw

    empty_space = fs.create_space("no-conv-docs").space_id
    app._feed_service = FeedService(
        app,
        blocks_port=OrgFsBlockMapPort(fs_fn=lambda: fs, space_fn=lambda _cid: empty_space),
        personal_port=OrgFsPersonalStatePort(fs_fn=lambda: fs, space_fn=lambda _v: space),
    )
    with pytest.raises(DaemonRequestError) as missing_doc:
        _call(app, "like.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, liked=True)
    assert missing_doc.value.code == "BLOCK_NOT_FOUND"
    assert block_path(DIRECT_ID) not in {e.path for e in fs.listdir(empty_space, "", recursive=True)}


def test_save_and_read_use_viewer_private_personal_state_and_reconcile_status() -> None:
    app, fs, space = _wired_app()
    assert _call(app, "save.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, saved=True) == {
        "conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "saved": True,
    }
    assert "personal/block-state.blocks" in {e.path for e in fs.listdir(space, "", recursive=True)}
    assert [(i["conversationId"], i["blockId"]) for i in _call(app, "list", list="saved")["items"]] == [
        (DIRECT_ID, DIRECT_RECAP_ID),
    ]
    assert _call(app, "list", WORKER_ID, list="saved")["items"] == []
    assert _call(app, "status") == {"relatedUnread": 3, "hasUnreadPosts": True}

    read1 = _call(app, "read", items=[
        {"conversationId": GROUP_ID, "blockId": RECAP_PUB_ID},
        {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID},
        {"conversationId": HIDDEN_GROUP_ID, "blockId": HIDDEN_RECAP_ID},
    ])
    assert read1["cleared"] == [
        {"conversationId": GROUP_ID, "blockId": RECAP_PUB_ID},
        {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID},
    ]
    assert _call(app, "read", items=[{"conversationId": GROUP_ID, "blockId": RECAP_PUB_ID}]) == {"cleared": []}
    assert _call(app, "status") == {"relatedUnread": 3, "hasUnreadPosts": False}

    read_rel = _call(app, "read", items=[
        {"conversationId": GROUP_ID, "blockId": REPLY_1_ID},
        {"conversationId": GROUP_ID, "blockId": REPLY_2_ID},
        {"conversationId": GROUP_ID, "blockId": MENTION_MSG_ID},
    ])
    assert len(read_rel["cleared"]) == 3
    assert _call(app, "status") == {"relatedUnread": 0, "hasUnreadPosts": False}


def test_replies_and_related_walk_reply_chain_and_dedupe_without_self_or_likes() -> None:
    app, _fs, _space = _wired_app()
    _call(app, "like.set", WORKER_ID, conversationId=GROUP_ID, blockId=RECAP_PUB_ID, liked=True)

    replies = _call(app, "replies.list", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert [r["messageId"] for r in replies["replies"]] == [MENTION_MSG_ID, REPLY_1_ID, SELF_REPLY_ID, REPLY_2_ID]
    assert replies["nextCursor"] is None

    related = _call(app, "related.list", org=ORG_DEV)
    ids = [item["messageId"] for item in related["items"]]
    assert ids == [REPLY_2_ID, REPLY_1_ID, MENTION_MSG_ID] and SELF_REPLY_ID not in ids
    by_msg = {item["messageId"]: item for item in related["items"]}
    assert (by_msg[REPLY_2_ID]["kind"], by_msg[REPLY_1_ID]["kind"], by_msg[MENTION_MSG_ID]["kind"]) == ("reply", "mention", "mention")
    assert _call(app, "related.list", org=ORG_EMPTY) == {"items": [], "nextCursor": None}


def test_unauthenticated_ipc_refused() -> None:
    app, _fs, _space = _wired_app()
    with pytest.raises(DaemonRequestError) as unauth:
        app._ipc_feed_request("feed.blocks.list", {}, "ipc")
    assert unauth.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED


def test_read_through_watermark_reconciles_with_feed_read_and_status() -> None:
    app, fs, space = _wired_app()
    latest_at = max(e["createdAtMs"] for e in app.conversations[GROUP_ID].entries)
    fs.mkdir(space, "personal")
    fs.write_text(
        space, "personal/block-state.blocks",
        json.dumps(
            {f"read_through:{OWNER_ID}:{GROUP_ID}": json.dumps({"throughAtMs": latest_at, "throughMessageId": REPLY_2_ID}, sort_keys=True)},
            sort_keys=True, separators=(",", ":"),
        ),
        blocks=True, create_only=True,
    )
    assert _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]["unread"] is False
    assert _call(app, "status", org=ORG_DEV) == {"relatedUnread": 0, "hasUnreadPosts": False}
    assert _call(app, "read", items=[{"conversationId": GROUP_ID, "blockId": RECAP_PUB_ID}]) == {"cleared": []}
