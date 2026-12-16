"""Group conversations share membership and keep independent message histories."""

from tests.daemon.conversations.group_delivery.delivery_support import row_ids, sweep, write_unannounced
from tests.daemon.conversations.group_messages.group_message_support import (
    group_daemon, handle, messages, refused, reply, send_params,
)
from tests.support.golden.app import golden_daemon as golden_daemon

CREATE = "conversations.group.create"
LIST = "conversations.group.list"
POST = "conversations.post"
UNREAD = "conversations.unread.list"
MARK = "conversations.read.mark"


def test_identity_and_replay(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    root = daemon.create(["alpha"])
    gid = root["groupId"]
    assert gid == root["conversationId"]
    args = dict(groupId=gid, title="release", idempotencyKey="first")
    first = handle(daemon, CREATE, **args)
    second = handle(daemon, CREATE, **{**args, "idempotencyKey": "second"})
    assert first == handle(daemon, CREATE, **args)
    assert refused(daemon, CREATE, **{**args, "title": "other"}).code == "INVALID_ARGUMENT"
    assert refused(daemon, CREATE, "alpha", **args).code == "CALLER_NOT_AUTHORIZED"
    assert refused(daemon, LIST, groupId=first["conversationId"]).code == "INVALID_ARGUMENT"
    other = daemon.create([], key="other")["groupId"]
    assert handle(daemon, CREATE, **{**args, "groupId": other})["conversationId"] != first["conversationId"]
    rows = handle(daemon, LIST, "alpha", groupId=gid)["conversations"]
    assert rows[0]["conversationId"] == gid
    assert len(rows) == 3
    assert {row["conversationId"] for row in rows} == {gid, first["conversationId"], second["conversationId"]}
    assert {row["groupId"] for row in rows} == {gid}
    assert {head["groupId"] for head in daemon.listed("alpha", kinds=["group"])["conversations"]} == {gid}


def test_current_members_and_delivery(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha"])["conversationId"]
    args = dict(groupId=gid, title="release", idempotencyKey="first")
    cid = handle(daemon, CREATE, **args)["conversationId"]
    handle(daemon, "conversations.members.remove", conversationId=gid,
           memberId=daemon.agent_id("alpha"), idempotencyKey="remove")
    handle(daemon, "conversations.members.add", conversationId=gid, member="beta", idempotencyKey="add")
    current = handle(daemon, "conversations.get", "beta", conversationId=cid)
    assert current["groupId"] == gid
    assert current["members"] == handle(daemon, CREATE, **args)["members"]
    post = send_params(cid, "topic", "group-topic-message-00001")
    for method, params in ((LIST, {"groupId": gid}), ("conversations.get", {"conversationId": cid}),
                           ("conversations.history", {"conversationId": cid}), (POST, post)):
        assert refused(daemon, method, "alpha", **params).code == "CONVERSATION_NOT_MEMBER"
    assert daemon.listed("alpha", kinds=["group"])["conversations"] == []
    handle(daemon, POST, **post, mentions=[daemon.agent_id("beta")])
    assert [msg["message"] for msg in messages(daemon, cid, "beta")] == ["topic"]
    assert messages(daemon, gid) == []
    assert len(row_ids(daemon, "beta", cid)) == 1
    sweep(daemon)
    assert not row_ids(daemon, "alpha")
    assert not row_ids(daemon, "beta", gid)
    [row] = row_ids(daemon, "beta", cid)
    reply(daemon, "beta", row, "done")
    assert [msg["message"] for msg in messages(daemon, cid)] == ["topic", "done"]
    assert messages(daemon, gid) == []


def test_unread_and_mark_are_scoped(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha"])["conversationId"]
    cid = handle(daemon, CREATE, groupId=gid, title="topic", idempotencyKey="new")["conversationId"]
    posted = handle(daemon, POST, **send_params(cid, "topic", "group-topic-message-00001"))
    mid = posted["messageId"]
    ids = [gid, cid]
    direct = "c." + "a" * 26
    assert refused(daemon, UNREAD, "alpha", conversationIds=[cid, direct]).code == "METHOD_NOT_FOUND"
    assert refused(daemon, MARK, "alpha", conversationId=direct, throughMessageId=mid).code == "METHOD_NOT_FOUND"
    rows = handle(daemon, UNREAD, "alpha", conversationIds=ids)["items"]
    assert {r["conversationId"]: r["unreadCount"] for r in rows} == {gid: 0, cid: 1}
    assert refused(daemon, MARK, "alpha", conversationId=gid, throughMessageId=mid).code == "MESSAGE_NOT_IN_CONVERSATION"
    assert handle(daemon, MARK, "alpha", conversationId=cid, throughMessageId=mid)["unreadCount"] == 0
    assert handle(daemon, UNREAD, "alpha", conversationIds=[cid])["items"][0]["lastReadMessageId"] == mid
    handle(daemon, "conversations.members.remove", conversationId=gid,
           memberId=daemon.agent_id("alpha"), idempotencyKey="remove")
    assert handle(daemon, UNREAD, "alpha", conversationIds=ids)["items"] == []
    assert refused(daemon, MARK, "alpha", conversationId=cid, throughMessageId=mid).code == "CONVERSATION_NOT_MEMBER"


def test_restart_and_replay_recheck_membership(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha", "beta"])["groupId"]
    cid = handle(daemon, CREATE, groupId=gid, title="topic", idempotencyKey="new")["conversationId"]
    post = send_params(cid, "early", "group-topic-message-00001")
    handle(daemon, POST, "alpha", **post)
    daemon.advance()
    write_unannounced(daemon, cid, "review", entry_id="before-restart",
                      at_ms=daemon.daemon.clock.ms(), mentions=(daemon.agent_id("alpha"), daemon.agent_id("beta")))
    handle(daemon, "conversations.members.remove", conversationId=gid,
           memberId=daemon.agent_id("alpha"), idempotencyKey="remove")
    assert refused(daemon, POST, "alpha", **post).code == "CONVERSATION_NOT_MEMBER"
    sweep(daemon)
    assert not row_ids(daemon, "alpha")
    assert len(row_ids(daemon, "beta", cid)) == 1


def test_child_first_post_follows_creation_at_a_frozen_clock(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha"])["groupId"]
    handle(daemon, POST, **send_params(gid, "before", "group-root-message-00001"))
    child = handle(daemon, CREATE, groupId=gid, title="topic", idempotencyKey="new")
    cid = child["conversationId"]
    handle(daemon, POST, **send_params(cid, "first", "group-topic-message-00001"))
    [message] = messages(daemon, cid)
    assert message["createdAtMs"] > child["createdAtMs"]
