"""Tests for daemon feed queries, ACL enforcement, and in-memory indexing."""

from __future__ import annotations

import pytest

from mobe.core.app.application.messaging.feed import (
    FeedService,
    OrgFsBlockMapPort,
    OrgFsPersonalStatePort,
)
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    ASKED_MSG_ID,
    DIRECT_ID,
    DIRECT_RECAP_ID,
    GROUP_ID,
    HIDDEN_GROUP_ID,
    HIDDEN_RECAP_ID,
    MISSING_GROUP_ID,
    ORG_DEV,
    ORG_EMPTY,
    ORG_UNJOINED,
    OWNER_ID,
    RECAP_DRAFT_ID,
    RECAP_PUB_ID,
    REVIEWER_ID,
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


def test_feed_list_returns_only_readable_published_recaps_sorted_with_pagination() -> None:
    app, _fs, _space = _wired_app()
    page1 = _call(app, "list", limit=1)
    assert page1["total"] == 2 and len(page1["items"]) == 1
    assert page1["items"][0]["conversationId"] == DIRECT_ID
    assert page1["items"][0]["blockId"] == DIRECT_RECAP_ID
    assert page1["items"][0]["ref"] == f"mobe://feed/{DIRECT_ID}/{DIRECT_RECAP_ID}"
    assert page1["nextCursor"] is not None

    page2 = _call(app, "list", limit=1, cursor=page1["nextCursor"])
    assert page2["total"] == 2 and len(page2["items"]) == 1
    assert page2["items"][0]["conversationId"] == GROUP_ID
    assert page2["items"][0]["blockId"] == RECAP_PUB_ID
    assert page2["items"][0]["editedAtMs"] is not None
    assert page2["items"][0]["canUnpublish"] is True
    assert page2["nextCursor"] is None


def test_feed_list_filters_by_org_tag_conversation_and_rejects_exclusive_or_unjoined() -> None:
    app, _fs, _space = _wired_app()
    assert [(i["conversationId"], i["blockId"]) for i in _call(app, "list", org=ORG_DEV)["items"]] == [(GROUP_ID, RECAP_PUB_ID)]
    assert _call(app, "list", org=ORG_EMPTY) == {"items": [], "total": 0, "nextCursor": None}
    assert [(i["conversationId"], i["blockId"]) for i in _call(app, "list", tag="design")["items"]] == [(DIRECT_ID, DIRECT_RECAP_ID)]
    assert [(i["conversationId"], i["blockId"]) for i in _call(app, "list", conversationId=GROUP_ID)["items"]] == [(GROUP_ID, RECAP_PUB_ID)]

    with pytest.raises(DaemonRequestError) as exclusive:
        _call(app, "list", tag="design", conversationId=GROUP_ID)
    assert exclusive.value.code == ipc_errors.INVALID_ARGUMENT
    assert exclusive.value.data == {"field": "conversationId", "reason": "exclusive with tag"}

    with pytest.raises(DaemonRequestError) as unjoined:
        _call(app, "list", org=ORG_UNJOINED)
    assert unjoined.value.code == ipc_errors.ORG_SPACE_NOT_JOINED
    assert unjoined.value.data == {"org": ORG_UNJOINED}


def test_feed_get_and_ref_resolve_enforce_membership_and_published_state() -> None:
    app, _fs, _space = _wired_app()
    got = _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert got["item"]["blockId"] == RECAP_PUB_ID and got["item"]["canUnpublish"] is True
    assert _call(app, "get", REVIEWER_ID, conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]["canUnpublish"] is False
    assert _call(app, "get", WORKER_ID, conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]["canUnpublish"] is True

    assert _call(app, "ref.resolve", ref=f"mobe://feed/{GROUP_ID}/{RECAP_PUB_ID}") == {
        "conversationId": GROUP_ID, "blockId": RECAP_PUB_ID, "org": ORG_DEV,
    }
    assert _call(app, "ref.resolve", ref=f"mobe://feed/{DIRECT_ID}/{DIRECT_RECAP_ID}") == {
        "conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "org": None,
    }

    for bad_block in (RECAP_DRAFT_ID, ASKED_MSG_ID, "missing-block"):
        with pytest.raises(DaemonRequestError) as missing:
            _call(app, "get", conversationId=GROUP_ID, blockId=bad_block)
        assert missing.value.code == "BLOCK_NOT_FOUND"

    with pytest.raises(DaemonRequestError) as forbidden:
        _call(app, "get", conversationId=HIDDEN_GROUP_ID, blockId=HIDDEN_RECAP_ID)
    assert forbidden.value.code == ipc_errors.CONVERSATION_NOT_MEMBER

    with pytest.raises(DaemonRequestError) as unknown_conv:
        _call(app, "get", conversationId=MISSING_GROUP_ID, blockId=RECAP_PUB_ID)
    assert unknown_conv.value.code == ipc_errors.CONVERSATION_NOT_FOUND

    with pytest.raises(DaemonRequestError) as bad_ref:
        _call(app, "ref.resolve", ref="https://example.com/feed/1")
    assert bad_ref.value.code == "FEED_REF_INVALID"


def test_acl_revocation_unpublish_edit_and_legacy_method_rejection() -> None:
    app, _fs, _space = _wired_app()
    _call(app, "read", items=[{"conversationId": GROUP_ID, "blockId": RECAP_PUB_ID}])
    assert _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]["unread"] is False

    recap = next(e for e in app.conversations[GROUP_ID].entries if e["messageId"] == RECAP_PUB_ID)
    recap["message"] = "updated recap body after follow-up"
    recap["editedAtMs"] = recap["editedAtMs"] + 10000
    app._feed_service.invalidate_conversation(GROUP_ID)
    after_edit = _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]
    assert after_edit["message"] == "updated recap body after follow-up" and after_edit["unread"] is False

    app.conversations[GROUP_ID].members = [m for m in app.conversations[GROUP_ID].members if m["memberId"] != REVIEWER_ID]
    assert _call(app, "list", REVIEWER_ID)["items"] == []
    with pytest.raises(DaemonRequestError) as revoked:
        _call(app, "get", REVIEWER_ID, conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert revoked.value.code == ipc_errors.CONVERSATION_NOT_MEMBER

    recap["published"] = False
    assert [(i["conversationId"], i["blockId"]) for i in _call(app, "list")["items"]] == [(DIRECT_ID, DIRECT_RECAP_ID)]
    with pytest.raises(DaemonRequestError) as hidden:
        _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert hidden.value.code == "BLOCK_NOT_FOUND"

    with pytest.raises(KeyError):
        app._ipc_feed_request("feed.list", {"from": OWNER_ID})
