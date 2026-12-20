"""Root traffic during a child write never fails the child write (#1546).

The guard is the root document's version, and plain root messages move it
too. Before #1546 the global lock kept root writes out of a child commit;
now each root write between a child's check and commit fails the guard, so
the child write must keep re-checking until it commits.
"""

from __future__ import annotations

from tests.daemon.conversations.group_messages.group_message_support import (
    group_daemon, handle, messages, send_params,
)
from tests.daemon.conversations.write_lock.lock_support import start
from tests.support.golden.app import golden_daemon as golden_daemon

ROOT_WRITES = 3


def test_a_child_post_commits_while_root_messages_land_on_every_attempt(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid = daemon.create(["alpha", "beta"])["groupId"]
    cid = handle(daemon, "conversations.group.create", groupId=gid, title="topic",
                 idempotencyKey="topic")["conversationId"]
    original = daemon.fs.write_text
    landed: list[object] = []

    def write_text(space, path, content, **options):
        if path.endswith(f"/{cid}.blocks") and len(landed) < ROOT_WRITES:
            index = len(landed)
            root = start(lambda: handle(daemon, "conversations.post", "beta",
                                        **send_params(gid, f"root {index}", f"r{index}" * 12)))
            landed.append(root)
            assert root.join(10) and root.error is None
        return original(space, path, content, **options)

    monkeypatch.setattr(daemon.fs, "write_text", write_text)
    handle(daemon, "conversations.post", "alpha", **send_params(cid, "child", "c" * 24))
    assert len(landed) == ROOT_WRITES
    assert [row["message"] for row in messages(daemon, cid)] == ["child"]
    assert sorted(row["message"] for row in messages(daemon, gid)) == [f"root {i}" for i in range(ROOT_WRITES)]
