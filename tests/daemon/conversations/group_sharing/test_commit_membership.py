"""Root membership at child commits and at delivery recovery."""

from dataclasses import replace

import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.app.composition.conversations.placement import OwnerHomeGroupPlacement
from mobe.core.domain.messaging.conversations import RecordUnavailable
from mobe.core.domain.messaging.conversations.groups import GroupLog
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.runtime.ports import StorageError
from mobe.kernel import ORGFS_CONTENT_PENDING, DaemonRequestError
from tests.daemon.conversations.group_delivery.delivery_support import row_ids, sweep, write_unannounced
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER, group_daemon, handle, history, messages, refused, send_params,
)
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.support.actor_hosts import module_actor_host_registry
from tests.support.golden.app import golden_daemon as golden_daemon


def _topic(daemon):
    gid = daemon.create(["alpha", "beta"])["groupId"]
    cid = handle(daemon, "conversations.group.create", groupId=gid, title="topic",
                 idempotencyKey="topic")["conversationId"]
    return gid, cid


def _remove(daemon, gid):
    handle(daemon, "conversations.members.remove", conversationId=gid,
           memberId=daemon.agent_id("alpha"), idempotencyKey="remove")


@pytest.mark.parametrize("operation", ["edit", "post", "feed"])
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("pending", [False, True])
def test_membership_before_commit(golden_daemon, monkeypatch, operation, retry, pending):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    mid = handle(daemon, "conversations.post", "alpha",
                 **send_params(cid, "initial", "a" * 24, kind="recap"))["messageId"]
    method = "conversations.post"
    params = send_params(cid, "late", "b" * 24)
    if operation == "edit":
        method = "conversations.block.edit"
        params = dict(conversationId=cid, blockId=mid, message="late")
    elif operation == "feed":
        handle(daemon, "feed.blocks.publish", conversationId=cid, blockId=mid, published=True)
        params.update(replyTo=mid, feedBlockId=mid)
    original_read = daemon.fs.read_text
    hook = "write_text" if retry else "read_text_snapshot"
    original = getattr(daemon.fs, hook)
    fired = False

    def interleave(space, path, *args, **kwargs):
        nonlocal fired
        if not fired and path.endswith(f"/{cid}.blocks"):
            fired = True
            if pending:
                _block_root(monkeypatch, daemon, gid, ORGFS_CONTENT_PENDING)
            else:
                _remove(daemon, gid)
            if retry:
                raise StorageError("stale-write")
        return original(space, path, *args, **kwargs)

    monkeypatch.setattr(daemon.fs, hook, interleave)
    error = refused(daemon, method, "alpha", **params)
    assert fired and error.code == ("DAEMON_UNAVAILABLE" if pending else "CONVERSATION_NOT_MEMBER")
    if pending:
        monkeypatch.setattr(daemon.fs, "read_text", original_read)
    assert [row["message"] for row in messages(daemon, cid)] == ["initial"]


def test_frozen_clock_rejoin(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    mentions = [daemon.agent_id(name) for name in ("alpha", "beta")]

    def defer_delivery(app, entry, state, *, projection):
        assert projection.projected_joins is None

    with monkeypatch.context() as patch:
        patch.setattr("mobe.core.app.application.messaging.inbox_surface.groups.messages.deliver_written",
                      defer_delivery)
        for key in ("a", "b"):
            handle(daemon, "conversations.post", **send_params(cid, key, key * 24, mentions=mentions))
    _remove(daemon, gid)
    handle(daemon, "conversations.members.add", conversationId=gid, member="alpha", idempotencyKey="again")
    sweep(daemon)
    assert not row_ids(daemon, "alpha", cid)
    assert len(row_ids(daemon, "beta", cid)) == 2
    handle(daemon, "conversations.post", **send_params(cid, "new", "c" * 24, mentions=mentions))
    sweep(daemon)
    assert len(row_ids(daemon, "alpha", cid)) == 1


def _block_root(monkeypatch, daemon, gid, code, partial=False):
    original = daemon.fs.read_text
    if partial:
        spaces = OwnerHomeGroupPlacement.read_spaces
        monkeypatch.setattr(OwnerHomeGroupPlacement, "read_spaces",
                            lambda self, fs: (*spaces(self, fs), "pending"))

    def read(space, path):
        if path.endswith(f"/{gid}.blocks") and (not partial or space == "pending"):
            raise StorageError(code)
        if space == "pending":
            raise StorageError("unknown-doc")
        return original(space, path)

    monkeypatch.setattr(daemon.fs, "read_text", read)


@pytest.mark.parametrize("code", [ORGFS_CONTENT_PENDING, "unknown-doc"])
def test_sweep_continues(golden_daemon, monkeypatch, code):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    healthy = daemon.create(["alpha"], key="healthy")["groupId"]
    daemon.advance()
    for group in (cid, healthy):
        write_unannounced(daemon, group, "review", entry_id=group, at_ms=daemon.daemon.clock.ms(),
                          mentions=(daemon.agent_id("alpha"),))
    monkeypatch.setattr(GroupLog, "groups", lambda self: (gid, cid, healthy))
    _block_root(monkeypatch, daemon, gid, code)
    for _ in range(2):
        with pytest.raises((RuntimeError, RecordUnavailable)):
            sweep(daemon)
        assert not row_ids(daemon, "alpha", cid)
        assert len(row_ids(daemon, "alpha", healthy)) == 1


@pytest.mark.parametrize("partial", [True, False])
def test_pending_is_not_absence(golden_daemon, monkeypatch, partial):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    mid = handle(daemon, "conversations.post", **send_params(gid, "initial", "a" * 24))["messageId"]
    _block_root(monkeypatch, daemon, gid, ORGFS_CONTENT_PENDING, partial)
    if partial:
        assert history(daemon, cid)["pageCompleteness"] == "syncing"
        assert refused(daemon, "conversations.history", "alpha", conversationId=cid).code == "CONVERSATION_NOT_MEMBER"
    for method, params in (
        ("conversations.unread.list", dict(conversationIds=[gid])),
        ("conversations.read.mark", dict(conversationId=gid, throughMessageId=mid)),
        ("conversations.group.create", dict(groupId=gid, title="next", idempotencyKey="next")),
        ("conversations.group.list", dict(groupId=gid)),
    ):
        assert refused(daemon, method, "alpha" if method.endswith(".list") else OWNER,
                       **params).code == "DAEMON_UNAVAILABLE"


def test_pending_at_association_commit(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha"])["groupId"]
    original = daemon.fs.read_text_snapshot

    with monkeypatch.context() as patch:
        def interleave(space, path):
            _block_root(patch, daemon, gid, ORGFS_CONTENT_PENDING)
            return original(space, path)

        patch.setattr(daemon.fs, "read_text_snapshot", interleave)
        error = refused(daemon, "conversations.group.create", groupId=gid, title="new", idempotencyKey="new")
        assert error.code == "DAEMON_UNAVAILABLE"
    assert len(handle(daemon, "conversations.group.list", groupId=gid)["conversations"]) == 1


def test_recovery_requires_join_evidence_only_for_children(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    daemon.advance()
    for group in (gid, cid):
        write_unannounced(daemon, group, "review", entry_id=group, at_ms=daemon.daemon.clock.ms(),
                          mentions=(daemon.agent_id("alpha"),))
    original = GroupLog.read_status

    def untagged(log, group):
        read = original(log, group)
        return replace(read, entries=tuple(replace(row, mention_joins=()) for row in read.entries))

    monkeypatch.setattr(GroupLog, "read_status", untagged)
    sweep(daemon)
    assert len(row_ids(daemon, "alpha", gid)) == 1
    assert not row_ids(daemon, "alpha", cid)


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("rejoin", [False, True])
@pytest.mark.parametrize("method", ["conversations.post", "message.send", "message.reply"])
@pytest.mark.parametrize("changed", ["sender", "mention"])
def test_post_keeps_the_joins_checked_before_commit(golden_daemon, monkeypatch, child, rejoin, method, changed):
    from tests.daemon.conversations.group_messages.group_message_support import reply_refused

    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, topic = _topic(daemon)
    cid = topic if child else gid
    sender, mentioned = ("alpha", "beta") if changed == "sender" else ("beta", "alpha")
    mentions = [daemon.agent_id(mentioned)]
    handle(daemon, "conversations.post", **send_params(
        cid, "first", "a" * 24, mentions=[daemon.agent_id(sender)]))
    [pending] = row_ids(daemon, sender, cid)
    original = GroupLog.append
    fired = []

    def interleave(log, group, entries, **kwargs):
        if group == cid and not entries[0].system and not fired:
            fired.append(True)
            _remove(daemon, gid)
            if rejoin:
                handle(daemon, "conversations.members.add", conversationId=gid,
                       member="alpha", idempotencyKey="again")
        return original(log, group, entries, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(GroupLog, "append", interleave)
        if method == "message.reply":
            error = reply_refused(daemon, sender, pending, "late", mentions=mentions)
        else:
            error = refused(daemon, method, sender, **send_params(cid, "late", "b" * 24, mentions=mentions))
    expected = "CONVERSATION_NOT_MEMBER" if changed == "sender" and not rejoin else "INVALID_ARGUMENT"
    assert fired and error.code == expected
    assert [row["message"] for row in messages(daemon, cid)] == ["first"]
    sweep(daemon)
    assert not row_ids(daemon, mentioned, cid)
    if rejoin:
        handle(daemon, "conversations.post", sender, **send_params(cid, "fresh", "c" * 24, mentions=mentions))
        assert [row["message"] for row in messages(daemon, cid)] == ["first", "fresh"]
        assert len(row_ids(daemon, mentioned, cid)) == 1


@pytest.mark.parametrize("rejoin", [False, True])
def test_post_rechecks_the_original_sender_after_a_version_conflict(golden_daemon, monkeypatch, rejoin):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, _ = _topic(daemon)
    original = daemon.fs.write_text
    attempts = []

    def interleave(space, path, *args, **kwargs):
        if path.endswith(f"/{gid}.blocks") and not attempts:
            attempts.append(path)
            _remove(daemon, gid)
            if rejoin:
                handle(daemon, "conversations.members.add", conversationId=gid,
                       member="alpha", idempotencyKey="again")
            raise StorageError("stale-write")
        return original(space, path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(daemon.fs, "write_text", interleave)
        error = refused(daemon, "conversations.post", "alpha", **send_params(
            gid, "late", "a" * 24, mentions=[daemon.agent_id("beta")]))
    assert attempts and error.code == ("INVALID_ARGUMENT" if rejoin else "CONVERSATION_NOT_MEMBER")
    assert not messages(daemon, gid)
    sweep(daemon)
    assert not row_ids(daemon, "beta", gid)


def _guest_inbox(guest):
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(
        author="user:guest", actor_host_factory=lambda: ActorHostCustody(
            owner="orgfs", fallback=module_actor_host_registry)))
    return guest, "user:guest"


@pytest.mark.parametrize("changed", ["sender", "mention"])
@pytest.mark.parametrize("during", ["projection", "authority"])
def test_inflight_post_cannot_move_to_a_new_join(golden_daemon, monkeypatch, changed, during):
    from mobe.core.app.application.messaging.inbox_surface.groups import messages

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest, reader = _guest_inbox(second.app)
    author = "org/support/" + reader
    alpha = boot.agent_id("alpha")
    target, member = (reader, author) if changed == "sender" else (alpha, "alpha")
    sends, rejected, changed_join = [], [], []
    original = messages.append_message
    transmit = second.channel.send

    def post(key):
        params = {"conversationId": cid, "idempotencyKey": key, "message": key, "mentions": [alpha]}
        return messages.send_to_group(guest, params, sender=reader, summary="test", block={})

    def count(route, group, action, data, **kwargs):
        if action == "post":
            sends.append(data["join"])
        return transmit(route, group, action, data, **kwargs)

    def interleave(app, log, entry, **kwargs):
        if not changed_join and (app is guest) == (during == "projection"):
            before = dict(second.current()[cid][2].state.join_ids)[target]
            boot.call("conversations.members.remove", conversationId=cid, memberId=target, idempotencyKey="out")
            new = boot.call(ADD, conversationId=cid, member=member, idempotencyKey="back")["entryId"]
            assert new and new != before
            changed_join.append(new)
            first.sync()
            assert dict(second.current()[cid][2].state.join_ids)[target] == new
        try:
            return original(app, log, entry, **kwargs)
        except DaemonRequestError as exc:
            if app is boot.app:
                rejected.append(exc.code)
            raise

    try:
        boot.call(ADD, conversationId=cid, member=author, idempotencyKey="add")
        first.sync()
        monkeypatch.setattr(second.channel, "send", count)
        monkeypatch.setattr(messages, "append_message", interleave)
        with pytest.raises(DaemonRequestError) as stale:
            post("old")
        assert len(changed_join) == 1
        if during == "projection":
            assert stale.value.code == "INVALID_ARGUMENT" and not sends
        else:
            assert stale.value.code == "SUBMIT_OUTCOME_UNKNOWN"
            assert rejected == ["INVALID_ARGUMENT"] and len(sends) == 1
        assert not [row for row in first.local().read_status(cid).entries if not row.system]
        assert post("new")["messageId"]
        [stored] = [row for row in first.local().read_status(cid).entries if not row.system]
        assert stored.body == b"new"
        assert (stored.sender_join if changed == "sender" else stored.mention_joins[0]) == changed_join[0]
    finally:
        first.close()
        second.close()


def test_stale_view_after_removal_cannot_post_and_withdrawal_ends_access(golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.messages import send_to_group

    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest, reader = _guest_inbox(second.app)
    accepted = []
    accept = first._accept

    def observe(*args):
        accepted.append(accept(*args))
        return accepted[-1]

    def post(key):
        with pytest.raises(DaemonRequestError) as raised:
            send_to_group(guest, {"conversationId": cid, "idempotencyKey": key, "message": "draft"},
                          sender=reader, summary="draft", block={})
        return raised.value.code

    try:
        boot.call(ADD, conversationId=cid, member="org/support/" + reader, idempotencyKey="enter")
        first.sync()
        boot.call("conversations.members.remove", conversationId=cid, memberId=reader, idempotencyKey="leave")
        assert second.current()[cid][2].state.member(reader)
        monkeypatch.setattr(first, "_accept", observe)
        assert post("stale") == "SUBMIT_OUTCOME_UNKNOWN"
        assert accepted == [False]
        first.sync()
        assert cid not in second.current()
        assert post("withdrawn") == "CONVERSATION_NOT_FOUND"
        assert accepted == [False]
        assert not [row for row in first.local().read_status(cid).entries if not row.system]
    finally:
        first.close()
        second.close()
