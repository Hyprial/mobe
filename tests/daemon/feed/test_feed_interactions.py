"""Tests for feed likes, saves, reads, replies, related events, and status."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.messaging.feed import FeedService
from mobe.core.domain.messaging.interface import ConversationReactions, PersonalState, block_path, read_blocks
from mobe.core.domain.messaging.feed import personal as personal_module
from mobe.core.domain.messaging.feed.personal import ViewerState
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import group_daemon, handle, make_group, send
from tests.support.golden.app import golden_daemon as golden_daemon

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
    build_demo_app as _wired_app,
    call as _call,
)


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
        blocks_port=ConversationReactions(lambda: (fs, empty_space)),
        personal_port=PersonalState(lambda: (fs, space)),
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


def test_save_readback_failure_reports_saved_unknown_outcome(monkeypatch) -> None:
    app, fs, _space = _wired_app()
    real_write, real_read = fs.write_text, fs.read_text
    written = False

    def write(*args, **kwargs):
        nonlocal written
        result = real_write(*args, **kwargs)
        written = True
        return result

    def read(*args, **kwargs):
        if written:
            raise OrgFsError("unavailable", {"message": "injected read failure"})
        return real_read(*args, **kwargs)

    monkeypatch.setattr(fs, "write_text", write)
    monkeypatch.setattr(fs, "read_text", read)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "save.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, saved=True)
    assert refused.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert refused.value.data == {"commitState": "saved"}


def test_save_unknown_write_reports_unknown_outcome(monkeypatch) -> None:
    app, fs, _space = _wired_app()

    def write(*args, **kwargs):
        raise OrgFsError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"})

    monkeypatch.setattr(fs, "write_text", write)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "save.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, saved=True)
    assert (refused.value.code, refused.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"}
    )


def test_personal_directory_unknown_failure_is_plain_unavailable(monkeypatch) -> None:
    app, fs, _space = _wired_app()

    def fail_mkdir(*_args, **_kwargs):
        raise StorageError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"})

    monkeypatch.setattr(fs, "mkdir", fail_mkdir)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "save.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, saved=True)
    assert refused.value.code == ipc_errors.DAEMON_UNAVAILABLE


def test_personal_viewer_state_failure_after_write_is_saved_unknown(monkeypatch) -> None:
    app, fs, _space = _wired_app()
    real_write = fs.write_text
    real_decode = personal_module._decode
    written = False

    def write(*args, **kwargs):
        nonlocal written
        result = real_write(*args, **kwargs)
        written = True
        return result

    def decode(raw):
        if written:
            raise StorageError("viewer state construction failed")
        return real_decode(raw)

    monkeypatch.setattr(fs, "write_text", write)
    monkeypatch.setattr(personal_module, "_decode", decode)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "save.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, saved=True)
    assert (refused.value.code, refused.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"}
    )


def test_personal_saved_projection_failure_is_saved_unknown(monkeypatch) -> None:
    app, fs, _space = _wired_app()

    def fail_saved(_self, _cid, _bid):
        raise StorageError("saved projection failed")

    monkeypatch.setattr(ViewerState, "saved", fail_saved)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "save.set", conversationId=DIRECT_ID, blockId=DIRECT_RECAP_ID, saved=True)
    assert (refused.value.code, refused.value.data) == (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "saved"}
    )


def test_confirm_only_own_post_in_the_same_live_thread_before_pagination(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    cid = make_group(boot)
    bid, other = (
        send(boot, cid, "Recap", key=label, kind="recap")["messageId"] for label in ("first", "other")
    )
    for root in (bid, other):
        handle(boot, "feed.blocks.publish", conversationId=cid, blockId=root, published=True)
    parent = send(boot, cid, "Question", "alpha", key="parent", replyTo=bid)["messageId"]
    key = "Z" * 43
    args = dict(conversationId=cid, message="Answer", summary="Answer", replyTo=parent, feedBlockId=bid)
    send(boot, cid, "Answer", key="previous", replyTo=parent, feedBlockId=bid)
    posted = handle(boot, "conversations.post", **args, idempotencyKey=key)

    def page(*who, pending=key, root=bid):
        return handle(boot, "feed.blocks.replies.list", *who, conversationId=cid, blockId=root, limit=1,
                      **({"pendingOperationKey": pending} if pending is not None else {}))

    original = page(pending=None)
    assert original["nextCursor"] and [item["messageId"] for item in original["replies"]] == [parent]
    assert "confirmedReply" not in original
    checked = page()
    proof = checked.pop("confirmedReply")
    assert checked == original
    assert proof["messageId"] == posted["messageId"]
    assert proof["replyTo"]["messageId"] == parent
    assert proof["message"] == "Answer"
    assert key not in json.dumps(checked)
    assert "confirmedReply" not in page("alpha")
    assert "confirmedReply" not in page(pending="X" * 43)
    assert "confirmedReply" not in page(root=other)
    handle(boot, "feed.blocks.publish", conversationId=cid, blockId=bid, published=False)
    with pytest.raises(DaemonRequestError) as refused:
        page()
    assert refused.value.code == ipc_errors.BLOCK_NOT_FOUND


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
        app.dispatch_feed_request("feed.blocks.list", {}, "ipc")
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


@pytest.mark.parametrize("operation", ["stat", "read_text"])
def test_unreadable_conversation_is_not_an_empty_feed(monkeypatch, operation):
    from mobe.core.runtime.ports import StorageError

    app, fs, _ = _wired_app()
    original = getattr(fs, operation)

    def unavailable(space, path, *args, **kwargs):
        if path == block_path(GROUP_ID):
            raise StorageError("unavailable")
        return original(space, path, *args, **kwargs)

    monkeypatch.setattr(fs, operation, unavailable)
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        _call(app, "list", org=ORG_DEV, list="liked")


def test_feed_block_read_unknown_storage_failure_is_plain_unavailable(monkeypatch):
    app, fs, _space = _wired_app()
    real_read = fs.read_text

    def unavailable(space, path, *args, **kwargs):
        if path == block_path(GROUP_ID):
            raise OrgFsError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"})
        return real_read(space, path, *args, **kwargs)

    monkeypatch.setattr(fs, "read_text", unavailable)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert refused.value.code == ipc_errors.DAEMON_UNAVAILABLE


def test_incomplete_conversation_list_is_not_an_empty_feed(monkeypatch):
    app, _, _ = _wired_app()
    monkeypatch.setattr(app, "list_conversations", lambda *a, **kw: {"recordAvailable": False, "conversations": []})
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        _call(app, "list")


def test_feed_read_advances_only_the_conversation_watermark():
    app, fs, space = _wired_app()
    ids = [REPLY_2_ID, REPLY_1_ID, RECAP_PUB_ID]
    refs = [{"conversationId": GROUP_ID, "blockId": bid} for bid in ids]
    assert _call(app, "read", items=refs)["cleared"] == refs
    assert _call(app, "read", items=refs[1:])["cleared"] == []
    stored = json.loads(fs.read_text(space, "personal/block-state.blocks")[0])
    key = f"read_through:{OWNER_ID}:{GROUP_ID}"
    position = next(name for name in stored if name.startswith("read_position:"))
    assert set(stored) == {key, position}
    assert json.loads(position.removeprefix("read_position:"))[::3] == [OWNER_ID, REPLY_2_ID]
    assert json.loads(stored[key])["throughMessageId"] == REPLY_2_ID
    assert _call(app, "status", org=ORG_DEV)["relatedUnread"] == 0
    assert _call(app, "get", WORKER_ID, conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]["unread"]


def test_like_must_match_both_key_identities():
    from mobe.core.domain.messaging.interface import update_blocks

    app, fs, space = _wired_app()
    wire = json.dumps({"kind": "like", "blockId": RECAP_PUB_ID, "principal": OWNER_ID, "active": True, "updatedAtMs": 2})
    update_blocks(fs, space, GROUP_ID, lambda rows: rows.update({
        f"reaction:like:{RECAP_PUB_ID}:": wire,
        f"reaction:like:{RECAP_PUB_ID}:{WORKER_ID}": wire,
        f"reaction:like:other:{OWNER_ID}": wire,
        f"reaction:like:{RECAP_PUB_ID}:{OWNER_ID}": json.dumps({**json.loads(wire), "updatedAtMs": -1}),
    }))
    item = _call(app, "get", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)["item"]
    assert item["likeCount"] == 0 and not item["liked"]


@pytest.mark.parametrize("field,value", [("recordAvailable", False), ("pageCompleteness", "syncing")])
def test_incomplete_history_never_populates_the_empty_index(monkeypatch, field, value):
    app, _, _ = _wired_app()
    with monkeypatch.context() as patch:
        patch.setattr(app, "read_conversation_history", lambda *a, **kw: {field: value, "entries": []})
        with pytest.raises(ipc_errors.DaemonUnavailableError):
            _call(app, "list", org=ORG_DEV)
    assert _call(app, "list", org=ORG_DEV)["total"] == 1


def test_read_through_breaks_ties_by_message_id_and_never_regresses():
    app, _, _ = _wired_app()
    first, second = sorted([REPLY_1_ID, REPLY_2_ID])
    entries = app.conversations[GROUP_ID].entries
    instant = max(e["createdAtMs"] for e in entries)
    for entry in entries:
        if "replyTo" in entry and entry["messageId"] != MENTION_MSG_ID:
            entry["createdAtMs"] = instant
    replies = _call(app, "replies.list", conversationId=GROUP_ID, blockId=RECAP_PUB_ID)
    assert {first, second} <= {row["messageId"] for row in replies["replies"]}
    early, late = [{"conversationId": GROUP_ID, "blockId": bid} for bid in (first, second)]
    assert _call(app, "read", items=[early])["cleared"] == [early]
    assert _call(app, "status", org=ORG_DEV)["relatedUnread"] == 1
    assert _call(app, "read", items=[late, early, late])["cleared"] == [late]
    assert _call(app, "read", items=[early])["cleared"] == []
    assert _call(app, "status", org=ORG_DEV)["relatedUnread"] == 0


def test_stale_like_rechecks_publication_before_retry(monkeypatch):
    from mobe.core.runtime.ports import StorageError

    app, fs, space = _wired_app()
    original = fs.write_text

    def unpublish(home, path, *args, **kwargs):
        if path == block_path(GROUP_ID):
            recap = next(e for e in app.conversations[GROUP_ID].entries if e["messageId"] == RECAP_PUB_ID)
            recap["published"] = False
            raise StorageError("stale-write")
        return original(home, path, *args, **kwargs)

    monkeypatch.setattr(fs, "write_text", unpublish)
    with pytest.raises(DaemonRequestError) as rejected:
        _call(app, "like.set", conversationId=GROUP_ID, blockId=RECAP_PUB_ID, liked=True)
    assert rejected.value.code == ipc_errors.BLOCK_NOT_FOUND
    assert not any(key.startswith("reaction:") for key in read_blocks(fs, space, GROUP_ID))


def test_like_authorizes_before_the_snapshot_change(monkeypatch):
    from mobe.core.domain.messaging.conversations.record import blocks

    app, _, _ = _wired_app()
    original = blocks.update_blocks
    calls = []

    def observe(fs, space, cid, change, **kwargs):
        before = app.history_calls
        assert before > 0 and kwargs["retry"] is False
        result = original(fs, space, cid, change, **kwargs)
        calls.append(app.history_calls - before)
        return result

    monkeypatch.setattr(blocks, "update_blocks", observe)
    _call(app, "like.set", conversationId=GROUP_ID, blockId=RECAP_PUB_ID, liked=True)
    assert calls == [0]


@pytest.mark.parametrize("cid,bid", [
    (GROUP_ID, "late"), (GROUP_ID, "missing"), (GROUP_ID, SELF_REPLY_ID),
    (HIDDEN_GROUP_ID, HIDDEN_RECAP_ID),
])
def test_invalid_feed_read_rejects_batch_without_moving_any_position(cid, bid):
    app, fs, space = _wired_app()
    rows = app.conversations[GROUP_ID].entries
    rows.append({**rows[0], "messageId": "late", "blockId": "late", "createdAtMs": 1900000000000})
    first = {"conversationId": GROUP_ID, "blockId": RECAP_PUB_ID}
    _call(app, "read", items=[first])
    path = "personal/block-state.blocks"
    before = fs.read_text(space, path)[0]
    items = [{"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID}, {"conversationId": cid, "blockId": bid}]
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, "read", items=items)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert fs.read_text(space, path)[0] == before


@pytest.mark.parametrize("retry,conflict,expected", [(False, False, 1), (False, True, 1), (True, True, 2)])
def test_block_commit_attempts(monkeypatch, retry, conflict, expected):
    from mobe.core.domain.messaging.interface import update_blocks
    from mobe.core.runtime.ports import StorageError

    _, fs, space = _wired_app()
    writes = []
    write = fs.write_text

    def count(*args, **kwargs):
        writes.append(args[1])
        if conflict:
            raise StorageError("stale-write")
        return write(*args, **kwargs)

    monkeypatch.setattr(fs, "write_text", count)
    try:
        update_blocks(fs, space, GROUP_ID, lambda rows: rows.update(test="1"), retry=retry)
        assert not conflict
    except StorageError as error:
        assert conflict and error.code == "stale-write"
    assert writes == [block_path(GROUP_ID)] * expected


@pytest.mark.parametrize("action", ["write", "unpublish", "remove"])
def test_like_on_live_group(golden_daemon, monkeypatch, action):
    boot = group_daemon(golden_daemon, monkeypatch)
    cid = make_group(boot)
    bid = send(boot, cid, "Recap", key="race", kind="recap")["messageId"]
    ref = dict(conversationId=cid, blockId=bid)
    handle(boot, "feed.blocks.publish", **ref, published=True)
    placement = boot.app._conversation_placement
    space = placement.write_space(placement.authority())
    key = f"reaction:like:{bid}:{boot.agent_id('alpha')}"
    original = ConversationReactions.set_like
    calls = []

    def commit(self, *args, **kwargs):
        calls.append(boot.fs.stat(space, block_path(cid)).version)
        if action == "unpublish":
            handle(boot, "feed.blocks.publish", **ref, published=False)
        elif action == "remove":
            handle(boot, "conversations.members.remove", conversationId=cid,
                   memberId=boot.agent_id("alpha"), idempotencyKey="remove-alpha")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ConversationReactions, "set_like", commit)
    request = {**boot.caller("alpha"), **ref, "liked": True}
    if action == "write":
        boot.app.dispatch_feed_request("feed.blocks.like.set", request, "ipc")
        raw = read_blocks(boot.fs, space, cid)
        assert json.loads(raw[key])["principal"] == boot.agent_id("alpha")
        boot.app._feed_service = None
        item = boot.app.dispatch_feed_request("feed.blocks.get", {**boot.caller("beta"), **ref}, "ipc")["item"]
        assert item["likeCount"] == 1 and not item["liked"]
    else:
        with pytest.raises(DaemonRequestError) as error:
            boot.app.dispatch_feed_request("feed.blocks.like.set", request, "ipc")
        code = ipc_errors.BLOCK_NOT_FOUND if action == "unpublish" else ipc_errors.CONVERSATION_NOT_MEMBER
        assert error.value.code == code
        assert key not in read_blocks(boot.fs, space, cid)
    assert len(calls) == 1


def test_missing_messaging_org_provider_fails_closed(monkeypatch):
    app, _, _ = _wired_app()
    monkeypatch.setattr(app._conversation_placement, "org_spaces", None, raising=False)
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        _call(app, "list")
