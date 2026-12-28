"""Standalone single-position lost-index RED->GREEN probe node for #2698.

Uses only interfaces present on both dev f6120c528c and #2698:
open_conversations(placement, db, device=..., clock_ms=...) without delivery=,
and single-string done(reader, position, operation=...) without state=/reason=.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.core.domain.messaging.conversations.interface import open_conversations
from tests.daemon.orgfs.coordinator.support import Node

ANN, BOB = "user:u.ann", "user:u.bob"


class _Placement:
    def __init__(self, fs: Any, space: str) -> None:
        self._fs, self._space = fs, space

    def fs(self) -> Any:
        return self._fs

    read_fs = fs

    def authority(self) -> str:
        return "user:home"

    def read_spaces(self, fs: Any, authority: str) -> tuple[str, ...]:
        return (self._space,)

    def write_space(self, authority: str) -> str:
        return self._space


def test_lost_index_single_position_progress_persists_in_conversation_file(tmp_path: Path) -> None:
    now = [1_000]

    def clock() -> int:
        now[0] += 1
        return now[0]

    db = tmp_path / "mac.sqlite3"
    node = Node("user:mac", "mac")
    space = node.fs.create_space("home").space_id
    placement = _Placement(node.fs, space)
    talk, close = open_conversations(placement, db, device="mac", clock_ms=clock)
    try:
        talk.send(ANN, BOB, "only read", operation="1")
        waiting_first = talk.updates(BOB)
        assert [u.message.text for u in waiting_first] == ["only read"]
        talk.done(BOB, waiting_first[0].position, operation="read")
        talk.send(ANN, BOB, "not read yet", operation="2")
        assert [u.message.text for u in talk.updates(BOB)] == ["not read yet"]
        close()
        close = None
        db.unlink()
        talk, close = open_conversations(placement, db, device="mac", clock_ms=clock)
        assert [u.message.text for u in talk.updates(BOB)] == ["not read yet"]
    finally:
        if close is not None:
            close()
        node.close()
