"""Root membership is checked at commit time for child writes (#1546, design §B.4).

Every change callback that reads another conversation's blocks in the write
space records that document's version from the same read; the child write
carries it as a guard checked on the space actor in the commit's lock hold.
A root change landing between the check and the commit fails the write with
``stale-write`` and the retry re-checks against the new root.

The root change is made on another thread while the child write is parked
right before ``write_text``.  Under the old global lock that thread could not
commit (the join times out), which is the failing-first evidence.

Paths: child post (``GroupLog._append``), ``associate``, and the
``fold_group_values`` callbacks of ``conversations.block.edit``
(``apply_edit``), ``conversations.members.publish.set`` (``apply_right``),
``feed.blocks.publish`` (``apply_publish``) and the coverage ``mark`` shape.
"""

from __future__ import annotations

from typing import Any

from mobe.core.app.application.messaging.inbox_surface.blocks import policy
from mobe.core.app.application.messaging.inbox_surface.groups.requests import fold_group_values, read_group_for_blocks
from mobe.core.domain.messaging.interface import edit_key
from tests.daemon.conversations.group_messages.group_message_support import (
    group_daemon, handle, messages, refused, send_params,
)
from tests.daemon.conversations.write_lock.lock_support import start
from tests.support.golden.app import golden_daemon as golden_daemon

JOIN_SECONDS = 5


def _topic(daemon) -> tuple[str, str]:
    gid = daemon.create(["alpha", "beta"])["groupId"]
    cid = handle(daemon, "conversations.group.create", groupId=gid, title="topic",
                 idempotencyKey="topic")["conversationId"]
    return gid, cid


def _remove_alpha(daemon, gid: str):
    return lambda: handle(daemon, "conversations.members.remove", conversationId=gid,
                          memberId=daemon.agent_id("alpha"), idempotencyKey="remove")


class _Interleave:
    """Run *action* on another thread at the first write of *cid*, then write."""

    def __init__(self, monkeypatch, daemon, cid: str, action) -> None:
        self.guards: list[Any] = []
        self.joined: bool | None = None
        self.outcome = None
        original = daemon.fs.write_text

        def write_text(space, path, content, **options):
            if path.endswith(f"/{cid}.blocks"):
                self.guards.append(options.get("guards"))
                if self.outcome is None:
                    self.outcome = start(action)
                    self.joined = self.outcome.join(JOIN_SECONDS)
            return original(space, path, content, **options)

        monkeypatch.setattr(daemon.fs, "write_text", write_text)

    def assert_root_landed_between(self, gid: str) -> None:
        assert self.joined, "the root change could not commit while the child write was parked"
        assert self.outcome.error is None
        assert self.guards[0] and any(path.endswith(f"/{gid}.blocks") for path, _ in self.guards[0])


def test_a_child_post_is_refused_when_the_sender_leaves_the_root_before_commit(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    handle(daemon, "conversations.post", "alpha", **send_params(cid, "initial", "a" * 24))
    race = _Interleave(monkeypatch, daemon, cid, _remove_alpha(daemon, gid))
    error = refused(daemon, "conversations.post", "alpha", **send_params(cid, "late", "b" * 24))
    race.assert_root_landed_between(gid)
    assert error.code == "CONVERSATION_NOT_MEMBER"
    assert [row["message"] for row in messages(daemon, cid)] == ["initial"]


def test_associate_rechecks_a_root_that_moved_before_commit(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha", "beta"])["groupId"]
    original = daemon.fs.write_text
    seen: list[Any] = []
    outcome: list[Any] = []

    def write_text(space, path, content, **options):
        if path.endswith(".blocks") and f"/{gid}.blocks" not in path:
            seen.append(options.get("guards"))
            if not outcome:
                outcome.append(start(_remove_alpha(daemon, gid)))
                outcome.append(outcome[0].join(JOIN_SECONDS))
        return original(space, path, content, **options)

    monkeypatch.setattr(daemon.fs, "write_text", write_text)
    answer = handle(daemon, "conversations.group.create", groupId=gid, title="topic", idempotencyKey="topic")
    assert outcome and outcome[1], "the root change could not commit while associate was parked"
    assert outcome[0].error is None
    assert len(seen) == 2, "the moved root did not fail the first guarded write"
    root_path = f"conversations/{gid}.blocks"
    assert [dict(guards or ())[root_path] is not None for guards in seen] == [True, True]
    assert dict(seen[0])[root_path] != dict(seen[1])[root_path]
    listed = handle(daemon, "conversations.group.list", groupId=gid)["conversations"]
    assert [row["conversationId"] for row in listed].count(answer["conversationId"]) == 1
    members = {row["memberId"] for row in handle(daemon, "conversations.get", conversationId=answer["conversationId"])["members"]}
    assert daemon.agent_id("alpha") not in members


def test_an_edit_is_refused_when_the_author_leaves_the_root_before_commit(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    mid = handle(daemon, "conversations.post", "alpha", **send_params(cid, "initial", "a" * 24))["messageId"]
    race = _Interleave(monkeypatch, daemon, cid, _remove_alpha(daemon, gid))
    error = refused(daemon, "conversations.block.edit", "alpha", conversationId=cid, blockId=mid, message="late")
    race.assert_root_landed_between(gid)
    assert error.code == "CONVERSATION_NOT_MEMBER"
    assert [row["message"] for row in messages(daemon, cid)] == ["initial"]


def test_a_publish_right_for_a_member_removed_before_commit_is_refused(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    race = _Interleave(monkeypatch, daemon, cid, _remove_alpha(daemon, gid))
    error = refused(daemon, "conversations.members.publish.set", conversationId=cid,
                    memberId=daemon.agent_id("alpha"), canPublish=True)
    race.assert_root_landed_between(gid)
    assert error.code == "INVALID_ARGUMENT"


def test_a_publish_by_a_member_removed_before_commit_is_refused(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    mid = handle(daemon, "conversations.post", "alpha",
                 **send_params(cid, "initial", "a" * 24, kind="recap"))["messageId"]
    handle(daemon, "conversations.members.publish.set", conversationId=cid,
           memberId=daemon.agent_id("alpha"), canPublish=True)
    race = _Interleave(monkeypatch, daemon, cid, _remove_alpha(daemon, gid))
    error = refused(daemon, "feed.blocks.publish", "alpha", conversationId=cid, blockId=mid, published=True)
    race.assert_root_landed_between(gid)
    assert error.code == "CONVERSATION_NOT_MEMBER"


def test_the_coverage_mark_shape_is_refused_when_the_author_leaves_before_commit(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    mid = handle(daemon, "conversations.post", "alpha",
                 **send_params(cid, "initial", "a" * 24, kind="recap"))["messageId"]
    author = daemon.agent_id("alpha")
    read, _state = read_group_for_blocks(daemon.app, cid)
    refusals: list[str] = []

    def mark(values: dict[str, str]) -> None:
        _, state = fold_group_values(cid, values, read.entries, app=daemon.app)
        if state.member(author) is None:
            refusals.append("left")
            raise PermissionError("the writer has left the conversation")
        values.setdefault(edit_key(mid), "marker")

    race = _Interleave(monkeypatch, daemon, cid, _remove_alpha(daemon, gid))
    try:
        policy.mutate_overlay(daemon.app, cid, lambda _other: mark)
    except PermissionError:
        pass
    race.assert_root_landed_between(gid)
    assert refusals == ["left"]
    assert len(race.guards) == 1
