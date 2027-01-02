"""Real GoldenDaemon + LocalOrgFs integration tests via app.handle for feed.blocks.*."""

from __future__ import annotations

import json
from typing import Any

import pytest

from mobe.core.app.application.messaging.direct_users.peer import Route
from mobe.core.app.application.messaging.inbox_surface.groups import requests
from mobe.core.app.application.messaging.inbox_surface.groups.remote import exchange, seats
from mobe.core.domain.messaging.interface import block_path, read_blocks, update_blocks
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


def _admit(booted, group, patch):
    org = "group-support"
    space = booted.fs.create_space(org).space_id
    local = dict(uid=booted.app.trusted_owner_uid(), owner=booted.app.owner, deviceId=booted.app.node_id, addedAt="1")
    peer = dict(uid="u." + "g" * 26, owner="guest", deviceId="node-b", addedAt="2")
    view = dict(spaceId=space, tailnetId="net", authorityDeviceId=booted.app.node_id)
    route = Route(org, view, local, peer)
    patch.setattr(seats, "routes_for", lambda app: [route])
    patch.setattr(seats, "local_rosters", lambda app: [(org, view, local, [local, peer])])
    handle(booted, "conversations.members.add", conversationId=group,
           member=f"org/{org}/user:guest", idempotencyKey="admit")
    return route


@pytest.mark.parametrize("entry", ["immediate", "list", "chat", "recover"])
def test_first_publication_in_admitted_group(golden_daemon, monkeypatch, entry):
    booted = group_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    group = make_group(booted)
    route = _admit(booted, group, monkeypatch)
    booted.advance()
    original = send(booted, group, "First post", key="first-recap", kind="recap", tags=["first"])
    target = dict(conversationId=group, blockId=original["messageId"])
    assert handle(booted, "feed.blocks.publish", **target, published=True)["published"]

    if entry == "chat":
        chat = handle(booted, "conversations.history", conversationId=group)
        post, = (row for row in chat["entries"] if row.get("published"))
        target = dict(conversationId=post["conversationId"], blockId=post["messageId"])
    if entry == "recover":
        page = handle(booted, "feed.blocks.recover", BOUND_TARGET, org=route.org)
        assert page["state"] == "unpaired"
        assert len(page["items"]) == 1
        item = page["items"][0]
    elif entry == "list":
        page = handle(booted, "feed.blocks.list", org=route.org)
        assert page["total"] == len(page["items"]) == 1
        item = page["items"][0]
    else:
        item = handle(booted, "feed.blocks.get", org=route.org, **target)["item"]
    assert (item["org"], item["conversationId"], item["blockId"]) == (route.org, group, original["messageId"])
    assert item["message"] == "First post" and item["tags"] == ["first"]
    assert item["unread"]
    assert handle(booted, "feed.blocks.status", org=route.org)["hasUnreadPosts"]


def _publish(booted, cid, text):
    mid = send(booted, cid, text, key=text, kind="recap")["messageId"]
    target = dict(conversationId=cid, blockId=mid)
    assert handle(booted, "feed.blocks.publish", **target, published=True)["published"]
    return target


def test_admission_reference_stays_in_local_group_records(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    group = make_group(booted)
    route = _admit(booted, group, monkeypatch)
    target = _publish(booted, group, "post")
    mid = target["blockId"]
    read = requests.group_log(booted.app).read_status(group)
    record = json.loads(read_blocks(booted.fs, _space_of(booted), group)[mid])
    assert record["recapAdmission"] == read.first_admission.entry_id
    projection = [json.loads(line) for line in exchange._project(read, route)]
    projected, = (row for row in projection if row["entryId"] == mid)
    assert "recapAdmission" not in projected
    history = handle(booted, "conversations.history", conversationId=group)
    assert all("recapAdmission" not in item for item in history["entries"])
    del record["recapAdmission"]
    update_blocks(booted.fs, _space_of(booted), group, lambda rows: rows.update({mid: json.dumps(record)}))
    assert refused(booted, "feed.blocks.get", org=route.org, **target).code == ipc_errors.BLOCK_NOT_FOUND
    assert not handle(booted, "feed.blocks.status", org=route.org)["hasUnreadPosts"]
    history = handle(booted, "conversations.history", conversationId=group)
    assert any(row["messageId"] == mid and row["message"] == "post" for row in history["entries"])


@pytest.mark.parametrize("child", [False, True])
def test_read_only_posts_with_proven_origin(golden_daemon, monkeypatch, child):
    booted = group_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    group = make_group(booted)
    cid = group
    if child:
        cid = handle(booted, "conversations.group.create", groupId=group, title="topic",
                     idempotencyKey="topic")["conversationId"]
    earlier = _publish(booted, cid, "personal")
    private = make_group(booted, key="other")
    _publish(booted, private, "elsewhere")
    route = _admit(booted, group, monkeypatch)
    target = _publish(booted, cid, "now")
    booted.fs.create_space("group-elsewhere")

    for org in (route.org, "group-elsewhere"):
        expected = [target["blockId"]] if org == route.org else []
        for method in ("feed.blocks.list", "feed.blocks.recover"):
            rows = handle(booted, method, BOUND_TARGET, org=org)["items"]
            assert [row["blockId"] for row in rows] == expected
        assert refused(booted, "feed.blocks.get", org=org, **earlier).code == ipc_errors.BLOCK_NOT_FOUND
    assert refused(booted, "feed.blocks.get", org="group-elsewhere", **target).code == ipc_errors.BLOCK_NOT_FOUND
    assert handle(booted, "feed.blocks.get", "alpha", org=route.org, **target)["item"]["message"] == "now"
    handle(booted, "conversations.members.remove", conversationId=group,
           memberId=booted.agent_id("alpha"), idempotencyKey="remove")
    assert refused(booted, "feed.blocks.get", "alpha", org=route.org, **target).code == ipc_errors.CONVERSATION_NOT_MEMBER
    assert handle(booted, "feed.blocks.list", "alpha", org=route.org)["items"] == []
    handle(booted, "feed.blocks.publish", **target, published=False)
    assert refused(booted, "feed.blocks.get", org=route.org, **target).code == ipc_errors.BLOCK_NOT_FOUND
    assert handle(booted, "feed.blocks.list", org=route.org)["items"] == []


@pytest.mark.parametrize("change", ["tailnetId", "spaceId", "authorityDeviceId", "seat", "conflict"])
def test_recheck_pinned_origin_on_each_view(golden_daemon, monkeypatch, change):
    booted = group_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    group = make_group(booted)
    route = _admit(booted, group, monkeypatch)
    target = _publish(booted, group, "release")
    assert handle(booted, "feed.blocks.get", org=route.org, **target)["item"]["message"] == "release"

    if change == "seat":
        monkeypatch.setattr(seats, "local_rosters", lambda app: [])
    elif change == "conflict":
        other = booted.fs.create_space("group-elsewhere").space_id
        update_blocks(booted.fs, other, group, lambda rows: rows.update(marker="1"))
        assert handle(booted, "feed.blocks.list", org="group-elsewhere")["items"] == []
    else:
        route.view[change] = "different"
    assert handle(booted, "feed.blocks.recover", BOUND_TARGET, org=route.org)["items"] == []
    assert handle(booted, "feed.blocks.list", org=route.org)["items"] == []
    assert refused(booted, "feed.blocks.get", org=route.org, **target).code == ipc_errors.BLOCK_NOT_FOUND


def test_org_listing_skips_unrelated_group_history(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    private = make_group(booted, key="personal")
    _publish(booted, private, "personal-only")
    group = make_group(booted)
    route = _admit(booted, group, monkeypatch)
    current = _publish(booted, group, "current")
    read = booted.app.read_conversation_history
    scanned = []

    def observe(method, params, **kwargs):
        scanned.append(params["conversationId"])
        return read(method, params, **kwargs)

    monkeypatch.setattr(booted.app, "read_conversation_history", observe)
    page = handle(booted, "feed.blocks.list", org=route.org)
    assert [item["blockId"] for item in page["items"]] == [current["blockId"]]
    assert group in scanned and private not in scanned


def test_missing_roster_does_not_cache_a_false_empty_page(golden_daemon, monkeypatch):
    booted = group_daemon(golden_daemon, monkeypatch)
    pin_owner(booted.app, monkeypatch)
    group = make_group(booted)
    route = _admit(booted, group, monkeypatch)
    target = _publish(booted, group, "first")
    with monkeypatch.context() as unavailable:
        unavailable.setattr(seats, "local_rosters", lambda app: [])
        assert handle(booted, "feed.blocks.list", org=route.org)["items"] == []
    rows = handle(booted, "feed.blocks.list", org=route.org)["items"]
    assert [item["blockId"] for item in rows] == [target["blockId"]]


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
