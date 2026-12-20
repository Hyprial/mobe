# Decisions (slice #1547, design §B.5 item 2 "G5", §B.7 row "G5 单次持锁"):
# - The lane worker is the thread that runs the space command; it is found by
#   wrapping ``_execute_space_operation`` for one warm-up write.  Counting is
#   filtered by that thread so the effect lane or the caller never counts.
# - The test pins holds, not acquire calls: nested facade calls on the worker
#   re-enter the same ``RLock`` and stay one hold.
"""One space write command takes the space lock once on the lane worker."""

from __future__ import annotations

import threading
from typing import Any

from tests.daemon.orgfs.coordinator.support import OWNER, Node

from .support import SpaceLockProbe


def _worker_ident(node: Node, space_id: str) -> int:
    seen: list[int] = []
    original = node.fs._execute_space_operation

    def spy(operation: Any) -> object:
        seen.append(threading.get_ident())
        return original(operation)

    node.fs._execute_space_operation = spy
    try:
        node.fs.write_text(space_id, "warm.txt", "warm")
    finally:
        del node.fs._execute_space_operation
    assert seen, "the write did not run on the space command loop"
    return seen[-1]


def test_a_write_command_holds_the_space_lock_once_on_the_lane_worker() -> None:
    node = Node(OWNER, "node-owner")
    try:
        space_id = node.fs.create_space("team").space_id
        probe = SpaceLockProbe(node.fs, space_id)
        worker = _worker_ident(node, space_id)
        assert node.fs.drain_broadcasts((space_id,), timeout=5.0)
        probe.reset()

        node.fs.write_text(space_id, "notes.txt", "hello")
        assert node.fs.drain_broadcasts((space_id,), timeout=5.0)

        assert probe.count(worker) == 1, probe.holds
    finally:
        node.close()


def test_every_command_of_a_burst_holds_the_space_lock_once() -> None:
    node = Node(OWNER, "node-owner")
    try:
        space_id = node.fs.create_space("team").space_id
        probe = SpaceLockProbe(node.fs, space_id)
        worker = _worker_ident(node, space_id)
        assert node.fs.drain_broadcasts((space_id,), timeout=5.0)
        probe.reset()

        for index in range(5):
            node.fs.write_text(space_id, f"note-{index}.txt", str(index))
        assert node.fs.drain_broadcasts((space_id,), timeout=5.0)

        assert probe.count(worker) == 5, probe.holds
    finally:
        node.close()
