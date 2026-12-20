"""Root membership at child commits and at delivery recovery.

The injected root removal runs on its own thread: one thread holds one
conversation write lock at a time (#1546).
"""

import threading
from dataclasses import replace

import pytest

from mobe.core.app.composition.conversations.placement import OwnerHomeGroupPlacement
from mobe.core.domain.messaging.conversations import RecordUnavailable
from mobe.core.domain.messaging.conversations.groups import GroupLog
from mobe.core.runtime.ports import StorageError
from mobe.kernel import ORGFS_CONTENT_PENDING
from tests.daemon.conversations.group_delivery.delivery_support import row_ids, sweep, write_unannounced
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER, group_daemon, handle, history, messages, refused, send_params,
)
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
                remover = threading.Thread(target=_remove, args=(daemon, gid), daemon=True)
                remover.start()
                remover.join(10)
                assert not remover.is_alive()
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
