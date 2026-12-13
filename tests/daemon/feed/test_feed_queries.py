"""Tests for daemon feed queries, ACL enforcement, and in-memory indexing."""

from __future__ import annotations

import pytest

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
    build_demo_app as _wired_app,
    call as _call,
)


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


def test_can_reply_uses_send_authorization_independently_of_publish(monkeypatch):
    app, _, _ = _wired_app()
    original = app._authenticated_message_caller

    def authorize(params, *, method, trusted_origin):
        caller = original(params, method=method, trusted_origin=trusted_origin)
        if method == "message.send" and caller.sender == REVIEWER_ID:
            raise DaemonRequestError(ipc_errors.SENDER_NOT_AUTHENTICATED, "send denied")
        return caller

    monkeypatch.setattr(app, "_authenticated_message_caller", authorize)
    for who, allowed in ((REVIEWER_ID, False), (WORKER_ID, True)):
        item = _call(app, "get", who, conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]
        assert item["canReply"] is allowed


def test_direct_reply_obeys_the_hosted_send_grant(monkeypatch):
    app, _, _ = _wired_app()
    original = app._authenticated_message_caller
    peer = "user:u.ou_11111111111111111111111111111111"
    app.conversations[DIRECT_ID].entries[0]["to"] = peer
    checks = []

    def session(*args, **kwargs):
        caller = original(*args, **kwargs)
        caller.via = "session"
        return caller

    def deny(caller, targets):
        checks.append((caller, targets))
        raise DaemonRequestError(ipc_errors.TARGET_NOT_AUTHORIZED, "send denied")

    monkeypatch.setattr(app, "_authenticated_message_caller", session)
    monkeypatch.setattr(app, "_visibility_identity", str, raising=False)
    monkeypatch.setattr(app, "_enforce_send_to", deny, raising=False)
    item = _call(app, "get", WORKER_ID, conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID)["item"]
    assert not item["canReply"] and checks == [(WORKER_ID, (peer,))]
