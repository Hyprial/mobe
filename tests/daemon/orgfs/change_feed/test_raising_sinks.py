# Decisions (slice #1667, design group-share-incremental §2.1):
# - A sink runs after the store accepted the commit, so whatever it raises must
#   change neither the answer nor the state of the writer: the other watches are
#   told, the command ends, and the store holds the write.
# - ``str`` of a ``ValueError`` around a huge number raises itself, so the
#   report of a failure needs the same care as the failure.
"""What a listener that raises can do to a commit: nothing."""

from __future__ import annotations

import asyncio
import gc
import weakref
from typing import Any, Iterator

import pytest

from tests.daemon.orgfs.coordinator.support import OWNER, Node, clone_node

from .support import Feed, create, group


class Broken(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no text on purpose")


FAULTS = [OSError("ordinary"), asyncio.CancelledError(), ValueError(10**5000), Broken(), SystemExit(1)]


@pytest.fixture
def node() -> Iterator[Node]:
    made = Node(OWNER, "node-a", content_capacity=1)
    yield made
    made.close()


@pytest.fixture
def space_id(node: Node) -> str:
    made = str(node.fs.create_space("team").space_id)
    node.fs.mkdir(made, "conversations")
    return made


@pytest.mark.parametrize("fault", FAULTS, ids=lambda fault: type(fault).__name__)
def test_a_raising_sink_changes_nothing_for_the_writer(node: Node, space_id: str, fault: BaseException) -> None:
    def refuse(_space_id: str, _paths: frozenset[str] | None) -> None:
        raise fault

    create(node.fs, space_id, group("g1"), a="1")
    failing, feed = node.fs.watch_documents("conversations/", refuse), Feed(node.fs)
    moved = node.fs.move(space_id, group("g1"), group("other"))
    assert moved.path == group("other")
    assert feed.take() == [frozenset({group("g1"), group("other")})]
    registry = node.fs._registry(space_id)
    assert registry.in_command == 0 and not registry.pinned
    failing.close()
    for index in range(6):
        create(node.fs, space_id, group(f"n{index}"), a="1")
    assert len(registry.contents) <= 1
    stored = clone_node(node, space_id, OWNER, "node-b")
    try:
        assert stored.fs.read_text(space_id, group("other"))[0] == '{"a":"1"}'
        assert group("g1") not in {row.path for row in stored.fs.listdir(space_id, "conversations")}
    finally:
        stored.close()


def test_a_notice_about_everything_gets_a_second_attempt(node: Node, space_id: str) -> None:
    calls: list[Any] = []
    failing = {"times": 1}

    def sink(_space_id: str, paths: frozenset[str] | None) -> None:
        calls.append(paths)
        if failing["times"]:
            failing["times"] -= 1
            raise RuntimeError("busy")

    node.fs.watch_documents("conversations/", sink)
    ledger = node.fs._registry(space_id).changes
    node.fs.move(space_id, "conversations", "archive")
    assert calls == [None, None] and not len(ledger.owed)
    calls.clear()
    failing["times"] = 2
    node.fs.move(space_id, "archive", "conversations")
    assert calls == [None, None] and len(ledger.owed) == 1
    calls.clear()
    node.fs.mkdir(space_id, "elsewhere")
    assert calls == [None] and not len(ledger.owed)


def test_a_closed_watch_is_not_kept_by_what_it_is_owed(node: Node, space_id: str) -> None:
    def refuse(_space_id: str, _paths: frozenset[str] | None) -> None:
        raise RuntimeError("sink failed on purpose")

    watch = node.fs.watch_documents("conversations/", refuse)
    create(node.fs, space_id, group("g1"), a="1")
    kept = weakref.ref(watch)
    watch.close()
    del watch
    gc.collect()
    assert kept() is None
