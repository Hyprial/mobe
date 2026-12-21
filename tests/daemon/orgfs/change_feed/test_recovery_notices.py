# Decisions (slice #1667, design group-share-incremental §2.1, §2.2):
# - "All" and a new ledger generation differ: "all" alone keeps every cursor,
#   a new generation makes every cursor of the space invalid.  The generation
#   is part of the cursor, so cursors are compared here.
# - ``reload`` of the design is ``DocRegistry.reset`` since #1633: a failed
#   commit reads the whole space from the store again.
# - The batch is formed with ``Gate`` of ``batch_commit``; the store commit is
#   made to fail or to stop inside the store with that package's ``Steps``.
"""What a batch and a recovery report, and which cursors they end."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.orgfs.batch_commit.support import Gate, open_runtime
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, clone_node
from tests.daemon.orgfs.space_reads.support import ParkedNode

from .support import Feed, create, group, update


@pytest.fixture
def node() -> Iterator[ParkedNode]:
    made = ParkedNode(OWNER, "node-a")
    yield made
    made.stores.release.set()
    made.close()


@pytest.fixture
def space_id(node: ParkedNode) -> str:
    made = node.fs.create_space("team").space_id
    node.fs.mkdir(made, "conversations")
    create(node.fs, made, group("g1"), a="1")
    return made


def _generation(fs: Any, space_id: str) -> int:
    return fs._registry(space_id).changes.generation


def test_a_first_read_is_full_and_carries_every_block(node: ParkedNode, space_id: str) -> None:
    read = node.fs.read_blocks_since(space_id, group("g1"), None)
    assert (read.full, read.pending, dict(read.blocks), read.removed) == (True, False, {"a": "1"}, frozenset())
    with pytest.raises(OrgFsError) as missing:
        node.fs.read_blocks_since(space_id, group("nope"), None)
    assert missing.value.code == "unknown-doc"


def test_ordinary_commits_keep_the_generation(node: ParkedNode, space_id: str) -> None:
    peer = clone_node(node, space_id, OWNER, "node-b")
    try:
        cluster = Cluster(space_id, [node, peer])
        before = _generation(node.fs, space_id), _generation(peer.fs, space_id)
        update(node.fs, space_id, group("g1"), a="1", b="2")
        node.fs.invite(space_id, "user:bob", "ro")
        node.fs.move(space_id, "conversations", "archive")
        cluster.settle()
        assert peer.fs.stat(space_id, "archive/g1.jsonl")
        assert (_generation(node.fs, space_id), _generation(peer.fs, space_id)) == before
    finally:
        peer.close()


def test_a_failed_commit_reports_all_and_ends_every_cursor(node: ParkedNode, space_id: str) -> None:
    feed = Feed(node.fs)
    before = _generation(node.fs, space_id)
    cursor = node.fs.read_blocks_since(space_id, group("g1"), None).cursor
    node.stores.park(fail=True)
    node.stores.release.set()
    with pytest.raises(OrgFsError):
        update(node.fs, space_id, group("g1"), a="1", b="2")
    assert feed.take() == [None]
    assert _generation(node.fs, space_id) > before
    read = node.fs.read_blocks_since(space_id, group("g1"), cursor)
    assert (read.full, dict(read.blocks)) == (True, {"a": "1"}) and read.cursor != cursor


def test_a_failed_commit_of_only_the_tree_reports_all_too(node: ParkedNode, space_id: str) -> None:
    feed = Feed(node.fs)
    before = _generation(node.fs, space_id)
    node.stores.park(fail=True)
    node.stores.release.set()
    with pytest.raises(OrgFsError):
        node.fs.move(space_id, group("g1"), group("g2"))
    assert feed.take() == [None] and _generation(node.fs, space_id) > before


def test_a_space_that_cannot_be_opened_again_reports_all_once(
    node: ParkedNode, space_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = Feed(node.fs)
    before = _generation(node.fs, space_id)

    def refuse(_space_id: str, _create: bool) -> Any:
        raise OSError("the store stays closed on purpose")

    monkeypatch.setattr(node.fs, "_store_factory", refuse)
    node.stores.park(fail=True)
    node.stores.release.set()
    with pytest.raises(OrgFsError):
        update(node.fs, space_id, group("g1"), a="1", b="2")
    assert node.fs._registries[space_id].broken
    assert feed.take() == [None]
    assert node.fs._registries[space_id].changes.generation > before
    with pytest.raises(OrgFsError):
        create(node.fs, space_id, group("g2"), a="1")
    assert feed.take() == []


@pytest.mark.parametrize("fail", [False, True], ids=["committed", "failed"])
def test_a_batch_reports_once_and_only_after_its_commit(tmp_path: Path, fail: bool) -> None:
    runtime = open_runtime(tmp_path)
    try:
        fs = runtime.facade
        space_id = fs.create_space("team").space_id
        fs.mkdir(space_id, "conversations")
        before = _generation(fs, space_id)
        store = fs._registry(space_id).store
        real, during, sizes = store.commit, [], []

        def commit(batch: Any) -> Any:
            if len(batch.appends) > 2:
                during.extend(feed.notices)
                sizes.append(len(batch.appends))
                if fail and len(sizes) == 1:
                    raise OSError("the batch fails on purpose")
            return real(batch)

        store.commit = commit
        gate = Gate(fs, space_id)
        feed = Feed(fs)
        writes = gate.queue([
            lambda name=name: create(fs, space_id, group(name), a="1") for name in ("g1", "g2", "g3")
        ])
        gate.open(writes)
        assert sizes == [4] and during == []
        if fail:
            assert all(write.error is not None for write in writes)
            assert None in feed.take() and _generation(fs, space_id) > before
        else:
            assert feed.take() == [frozenset({group("g1"), group("g2"), group("g3")})]
            assert _generation(fs, space_id) == before
    finally:
        runtime.close()
