"""Root traffic never fails or starves child writes (#1546, design §B.4).

A child write holds its root's lock, so local root posts wait for it rather
than moving the guarded root version under it. Two cases:

- 1:3 — three root posts start while one child post is parked at its
  commit; they wait, the child commits first, every post lands;
- sustained — a writer posts to the root back to back while children post;
  every child post commits within a bound and every root post lands.
"""

from __future__ import annotations

import threading
import time

from tests.daemon.conversations.group_messages.group_message_support import (
    group_daemon, handle, messages, send_params,
)
from tests.daemon.conversations.write_lock.lock_support import remote_touch, start
from tests.support.golden.app import golden_daemon as golden_daemon

ROOT_POSTS = 3


def _topic(daemon) -> tuple[str, str]:
    gid = daemon.create(["alpha", "beta"])["groupId"]
    cid = handle(daemon, "conversations.group.create", groupId=gid, title="topic",
                 idempotencyKey="topic")["conversationId"]
    return gid, cid


def _root_post(daemon, gid: str, index: int):
    return lambda: handle(daemon, "conversations.post", "beta",
                          **send_params(gid, f"root {index}", f"r{index:02d}" * 8))


def test_three_root_posts_during_one_child_post_all_land(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    original = daemon.fs.write_text
    roots: list = []
    child_writes: list[int] = []

    def write_text(space, path, content, **options):
        if path.endswith(f"/{cid}.blocks"):
            child_writes.append(1)
            if not roots:
                roots.extend(start(_root_post(daemon, gid, index)) for index in range(ROOT_POSTS))
                time.sleep(0.2)
                assert all(root.alive for root in roots), "a root post landed inside the child write"
        return original(space, path, content, **options)

    monkeypatch.setattr(daemon.fs, "write_text", write_text)
    handle(daemon, "conversations.post", "alpha", **send_params(cid, "child", "c" * 24))
    assert all(root.join(10) for root in roots)
    assert [root.error for root in roots] == [None] * ROOT_POSTS
    assert child_writes == [1], "the child write was retried"
    assert [row["message"] for row in messages(daemon, cid)] == ["child"]
    assert sorted(row["message"] for row in messages(daemon, gid)) == [f"root {i}" for i in range(ROOT_POSTS)]


def test_a_busy_root_starves_no_child_post(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    stop = threading.Event()
    posted: list[int] = []

    def busy_root():
        index = 0
        while not stop.is_set() and index < 200:
            _root_post(daemon, gid, index)()
            posted.append(index)
            index += 1

    root = start(busy_root)
    try:
        time.sleep(0.05)
        durations = []
        for index in range(10):
            started = time.monotonic()
            handle(daemon, "conversations.post", "alpha", **send_params(cid, f"child {index}", f"c{index:02d}" * 8))
            durations.append(time.monotonic() - started)
    finally:
        stop.set()
    assert root.join(30) and root.error is None
    assert max(durations) < 5.0
    assert sorted(row["message"] for row in messages(daemon, cid)) == sorted(f"child {i}" for i in range(10))
    assert len(messages(daemon, gid)) == len(posted) and posted


def test_remote_root_updates_on_every_attempt_are_rechecked_within_the_budget(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    gid, cid = _topic(daemon)
    original = daemon.fs.write_text
    attempts: list[object] = []

    def write_text(space, path, content, **options):
        if path.endswith(f"/{cid}.blocks"):
            attempts.append(options.get("guards"))
            if len(attempts) <= ROOT_POSTS:
                remote_touch(daemon, gid, f"remote-{len(attempts)}")
        return original(space, path, content, **options)

    monkeypatch.setattr(daemon.fs, "write_text", write_text)
    handle(daemon, "conversations.post", "alpha", **send_params(cid, "child", "c" * 24))
    assert len(attempts) == ROOT_POSTS + 1
    assert all(guards for guards in attempts)
    assert [row["message"] for row in messages(daemon, cid)] == ["child"]
