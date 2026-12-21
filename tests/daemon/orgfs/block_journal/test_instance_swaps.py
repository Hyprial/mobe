# Decisions (slice #1667, design group-share-incremental §2.2, §6.1 "订阅（P1-2）"):
# - The design first tied a subscription to the instance.  pycrdt binds a
#   subscription to its thread, so it now lives for one change only; the rows
#   stay as tests, and no warning from pycrdt may appear in them.
# - One test per row of the design's table of instance replacements.  After
#   each one follow an added block and a delete-only update, because a state
#   vector does not move on a delete, and a dead subscription is silent.
# - ``_check`` starts from a cursor taken before the replacement when the row
#   keeps the log, so it also proves that nothing between was lost.
"""The key log survives every change of the instance behind a document."""

from __future__ import annotations

import gc
from typing import Any, Iterator

import pytest
from pycrdt import Map

from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument
from tests.daemon.orgfs.change_feed.support import create, group, update
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node, doc_id_of

G1 = group("g1")
pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")


@pytest.fixture
def node() -> Iterator[Node]:
    made = Node(OWNER, "node-a", content_capacity=2)
    yield made
    made.close()


@pytest.fixture
def space_id(node: Node) -> str:
    made = node.fs.create_space("team").space_id
    node.fs.mkdir(made, "conversations")
    create(node.fs, made, G1, a="1", b="2")
    return made


def _registry(node: Node, space_id: str) -> Any:
    return node.fs._registry(space_id)


def _cursor(node: Node, space_id: str) -> object:
    return node.fs.read_blocks_since(space_id, G1, None).cursor


def _check(node: Node, space_id: str, cursor: object) -> None:
    """An added block and a delete-only update are both in the log."""

    gc.collect()
    update(node.fs, space_id, G1, a="1", b="2", c="3")
    added = node.fs.read_blocks_since(space_id, G1, cursor)
    assert (added.full, dict(added.blocks), added.removed) == (False, {"c": "3"}, frozenset())
    gc.collect()
    update(node.fs, space_id, G1, a="1", c="3")
    removed = node.fs.read_blocks_since(space_id, G1, added.cursor)
    assert (removed.full, dict(removed.blocks), removed.removed) == (False, {}, {"b"})


def _evict(node: Node, space_id: str) -> None:
    doc_id = doc_id_of(node.fs, space_id, G1)
    for name in ("x1", "x2", "x3"):
        node.fs.write_text(space_id, f"{name}.txt", name)
    assert _registry(node, space_id).loaded(doc_id) is None


def test_the_first_load_of_an_opened_space(node: Node, space_id: str) -> None:
    peer = clone_node(node, space_id, OWNER, "node-b")
    try:
        _check(peer, space_id, _cursor(peer, space_id))
    finally:
        peer.close()


def test_a_created_document(node: Node, space_id: str) -> None:
    _check(node, space_id, _cursor(node, space_id))


def test_a_put_document_starts_a_new_log(node: Node, space_id: str) -> None:
    cursor = _cursor(node, space_id)
    registry, doc_id = _registry(node, space_id), doc_id_of(node.fs, space_id, G1)
    state = registry.content(doc_id).doc.get_update()
    registry.put_content(doc_id, _ContentDocument(client_id=registry.client_id, update=state))
    read = node.fs.read_blocks_since(space_id, G1, cursor)
    assert read.full
    _check(node, space_id, read.cursor)


def test_an_eviction_between_two_reads_loses_nothing(node: Node, space_id: str) -> None:
    cursor = _cursor(node, space_id)
    update(node.fs, space_id, G1, a="1", b="2", early="0")
    update(node.fs, space_id, G1, a="1", b="2")
    _evict(node, space_id)
    read = node.fs.read_blocks_since(space_id, G1, cursor)
    assert (read.full, dict(read.blocks), read.removed) == (False, {}, {"early"})
    _evict(node, space_id)
    _check(node, space_id, read.cursor)


def test_a_staged_copy_for_a_remote_update(node: Node, space_id: str) -> None:
    peer = clone_node(node, space_id, OWNER, "node-b")
    try:
        cluster = Cluster(space_id, [node, peer])
        cursor = _cursor(peer, space_id)
        update(node.fs, space_id, G1, a="1", b="2", c="3")
        cluster.settle()
        added = peer.fs.read_blocks_since(space_id, G1, cursor)
        assert (added.full, dict(added.blocks), added.removed) == (False, {"c": "3"}, frozenset())
        update(node.fs, space_id, G1, a="1", b="2")
        cluster.settle()
        removed = peer.fs.read_blocks_since(space_id, G1, added.cursor)
        assert (removed.full, dict(removed.blocks), removed.removed) == (False, {}, {"c"})
        _check(peer, space_id, removed.cursor)
    finally:
        peer.close()


def test_a_compaction(node: Node, space_id: str) -> None:
    cursor = _cursor(node, space_id)
    registry, doc_id = _registry(node, space_id), doc_id_of(node.fs, space_id, G1)
    before = registry.content(doc_id).doc
    registry.export_and_swap(doc_id)
    assert registry.content(doc_id).doc is not before
    _check(node, space_id, cursor)


def test_a_reset_ends_the_cursor_and_installs_again(node: Node, space_id: str) -> None:
    cursor = _cursor(node, space_id)
    registry = _registry(node, space_id)
    registry.reset(registry.store)
    node.fs._rematerialize(node.fs._space(space_id))
    read = node.fs.read_blocks_since(space_id, G1, cursor)
    assert read.full and dict(read.blocks) == {"a": "1", "b": "2"}
    _check(node, space_id, read.cursor)


def test_a_text_document_that_becomes_a_block_document(node: Node, space_id: str) -> None:
    path = group("late")
    node.fs.write_text(space_id, path, '{"a":"1"}')
    cursor = node.fs.read_blocks_since(space_id, path, None).cursor
    update(node.fs, space_id, path, a="1", b="2")
    read = node.fs.read_blocks_since(space_id, path, cursor)
    assert read.full and dict(read.blocks) == {"a": "1", "b": "2"}
    node.fs.move(space_id, G1, "aside.jsonl")
    node.fs.move(space_id, path, G1)
    _check(node, space_id, read.cursor)


def test_a_document_that_first_arrives_from_a_peer(node: Node, space_id: str) -> None:
    peer = clone_node(node, space_id, OWNER, "node-b")
    try:
        cluster = Cluster(space_id, [node, peer])
        create(node.fs, space_id, group("born"), a="1", b="2")
        cluster.settle()
        peer.fs.move(space_id, G1, "aside.jsonl")
        peer.fs.move(space_id, group("born"), G1)
        _check(peer, space_id, _cursor(peer, space_id))
    finally:
        peer.close()


def test_a_dropped_document_keeps_no_log(node: Node, space_id: str) -> None:
    _cursor(node, space_id)
    registry, doc_id = _registry(node, space_id), doc_id_of(node.fs, space_id, G1)
    assert doc_id in registry.journal.logs
    node.fs.remove(space_id, G1, permanent=True)
    assert doc_id not in registry.journal.logs


@pytest.mark.parametrize("step", ["observe", "unobserve"])
def test_a_failing_subscription_fails_no_write(
    node: Node, space_id: str, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    cursor = _cursor(node, space_id)
    real = getattr(Map, step)

    def refuse(self: Map, *args: Any) -> None:
        if step == "unobserve":
            real(self, *args)
        raise RuntimeError("the subscription failed on purpose")

    monkeypatch.setattr(Map, step, refuse)
    update(node.fs, space_id, G1, a="1", b="2", c="3")
    monkeypatch.undo()
    read = node.fs.read_blocks_since(space_id, G1, cursor)
    assert read.full and dict(read.blocks) == {"a": "1", "b": "2", "c": "3"}
    _check_after(node, space_id, read.cursor)


def _check_after(node: Node, space_id: str, cursor: object) -> None:
    update(node.fs, space_id, G1, a="1", c="3")
    removed = node.fs.read_blocks_since(space_id, G1, cursor)
    assert (removed.full, dict(removed.blocks), removed.removed) == (False, {}, {"b"})


def test_a_failing_recorder_fails_no_write(node: Node, space_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = _cursor(node, space_id)
    log = _registry(node, space_id).journal.logs[doc_id_of(node.fs, space_id, G1)]

    def refuse(_keys: object) -> None:
        raise RuntimeError("recording failed on purpose")

    monkeypatch.setattr(log, "add", refuse)
    update(node.fs, space_id, G1, a="1", b="2", c="3")
    read = node.fs.read_blocks_since(space_id, G1, cursor)
    assert read.full and dict(read.blocks) == {"a": "1", "b": "2", "c": "3"}
