"""Concurrent writers on one conversation lose nothing (#1546, design §B.7).

Three members post to one child conversation at once (a barrier releases
them together) while the owner removes one of them from the root:

- alpha's write is parked right before ``write_text`` until the removal has
  committed on another thread, so alpha's root check is stale at commit;
- beta's first write is durable but answers ``stale-write`` (a lost reply),
  so ``update_blocks`` retries over a document that already has the entry;
- gamma's first write is durable but answers ``unavailable``, and gamma
  retries the post with the same idempotency key.

Every expected entry is stored once, alpha's write is refused, and every
stored value reads back as the entry its writer was answered with.
"""

from __future__ import annotations

import threading

from mobe.core.domain.messaging.conversations.groups import GroupEntry
from mobe.core.domain.messaging.interface import read_blocks
from mobe.core.runtime.ports import StorageError
from tests.daemon.conversations.group_messages.group_message_support import (
    group_daemon, handle, messages, send_params,
)
from tests.daemon.conversations.write_lock.lock_support import start
from tests.support.golden.app import golden_daemon as golden_daemon

WAIT = 5


def test_three_writers_and_a_root_removal_keep_every_admitted_entry(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha", "beta", "gamma"])["groupId"]
    cid = handle(daemon, "conversations.group.create", groupId=gid, title="topic",
                 idempotencyKey="topic")["conversationId"]
    handle(daemon, "conversations.post", "beta", **send_params(cid, "seed", "s" * 24))
    at_commit, removed = threading.Event(), threading.Event()
    fired: set[str] = set()
    original = daemon.fs.write_text

    def write_text(space, path, content, **options):
        who = threading.current_thread().name
        if not path.endswith(f"/{cid}.blocks") or who in fired:
            return original(space, path, content, **options)
        fired.add(who)
        if who == "alpha":
            at_commit.set()
            removed.wait(WAIT)
            return original(space, path, content, **options)
        written = original(space, path, content, **options)
        if who == "beta":
            raise StorageError("stale-write")
        if who == "gamma":
            raise StorageError("unavailable")
        return written

    monkeypatch.setattr(daemon.fs, "write_text", write_text)
    barrier = threading.Barrier(4)
    keys = {"alpha": "a" * 24, "beta": "b" * 24, "gamma": "g" * 24}

    def post(who: str):
        def run():
            barrier.wait(WAIT)
            return handle(daemon, "conversations.post", who, **send_params(cid, who, keys[who]))

        return run

    def remove():
        barrier.wait(WAIT)
        assert at_commit.wait(WAIT)
        handle(daemon, "conversations.members.remove", conversationId=gid,
               memberId=daemon.agent_id("alpha"), idempotencyKey="remove")
        removed.set()

    writers = {who: start(post(who), who) for who in keys}
    remover = start(remove, "remover")
    assert remover.join(WAIT * 3) and all(writer.join(WAIT * 3) for writer in writers.values())
    assert remover.error is None
    assert removed.is_set(), "the root removal could not commit while alpha's write was parked"
    assert getattr(writers["alpha"].error, "code", None) == "CONVERSATION_NOT_MEMBER"
    assert writers["beta"].error is None
    assert writers["gamma"].error is not None
    retried = handle(daemon, "conversations.post", "gamma", **send_params(cid, "gamma", keys["gamma"]))

    rows = messages(daemon, cid)
    ids = [row["messageId"] for row in rows]
    assert len(ids) == len(set(ids))
    assert sorted(row["message"] for row in rows) == ["beta", "gamma", "seed"]
    placement = daemon.app._conversation_placement
    stored = read_blocks(daemon.fs, placement.write_space(placement.authority()), cid)
    entries = {key: GroupEntry.from_line(line) for key, line in stored.items()}
    answered = {"beta": writers["beta"].value["messageId"], "gamma": retried["messageId"]}
    for who, message_id in answered.items():
        entry = entries[message_id]
        assert entry is not None and entry.summary == who and entry.sender == daemon.agent_id(who)
    assert not any(entry and entry.sender == daemon.agent_id("alpha") for entry in entries.values())
