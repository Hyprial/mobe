# Decision record (#2202, design org-agent-list-from-cells §2.3.1):
# - The files are searched for the raw bytes of the old text.  Every case that
#   ends in "not found" first finds the text, or it would prove nothing.
# - The nodes use the real file store; synchronisation is the in-process
#   ``Cluster``, whose pull applies the tree before the content and whose
#   deliver keeps the order of publication, so both orders are covered.
"""A deleted document is compacted, so its overwritten text leaves the disk."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import commit as commit_module
from mobe.core.edge.adapters.storage.replicated_spaces.state import FileStateStore
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, MemoryBlobs, doc_id_of
from tests.support.actor_hosts import module_actor_host_registry

MEMBER = "user:member"
OLD = "WITHDRAWN-7f3a9c"
PATH = "agent.json"


class DiskNode:
    def __init__(self, root: Path, author: str, node_id: str) -> None:
        self.root, self.author, self.node_id = root, author, node_id
        self.events: list[str] = []
        self.stores: dict[str, FileStateStore] = {}
        self.fs = LocalOrgFs(
            author=author,
            node_id=node_id,
            blobs=MemoryBlobs(),
            store_factory=self._open,
            store_discard=lambda space_id: shutil.rmtree(root / space_id, ignore_errors=True),
            logger=lambda _level, event, **_fields: self.events.append(event),
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
        )

    def _open(self, space_id: str, create: bool) -> FileStateStore:
        store = self.stores[space_id] = FileStateStore.open(self.root / space_id, create=create)
        return store

    def on_disk(self, space_id: str, text: str = OLD) -> bool:
        files = [path for path in (self.root / space_id).rglob("*") if path.is_file()]
        assert files
        return any(text.encode() in path.read_bytes() for path in files)

    def with_records(self, space_id: str, doc_ids: list[str]) -> int:
        return sum(self.stores[space_id].has_records(doc_id) for doc_id in doc_ids)

    def close(self) -> None:
        self.fs.close_effects(timeout=5.0)
        for store in self.stores.values():
            store.close()


class Disk:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.nodes: list[DiskNode] = []

    def node(self, name: str, author: str = OWNER) -> DiskNode:
        node = DiskNode(self.root / name, author, f"node-{name}")
        self.nodes.append(node)
        return node

    def reopen(self, node: DiskNode, space_id: str) -> DiskNode:
        node.close()
        again = DiskNode(node.root, node.author, node.node_id)
        self.nodes[self.nodes.index(node)] = again
        again.fs.load_space(space_id)
        return again

    def pair(self) -> tuple[DiskNode, DiskNode, str, Cluster]:
        """Owner and member, both holding a document with old text."""

        a, b = self.node("a"), self.node("b", MEMBER)
        space_id = a.fs.create_space("team").space_id
        a.fs.invite(space_id, MEMBER, "rw")
        a.fs.write_text(space_id, PATH, f"{OLD} first")
        a.fs.write_text(space_id, PATH, f"{OLD} second")
        shutil.copytree(a.root / space_id, b.root / space_id)
        b.fs.load_space(space_id)
        cluster = Cluster(space_id, [a, b])  # type: ignore[list-item]
        cluster.settle()
        assert a.on_disk(space_id) and b.on_disk(space_id)
        return a, b, space_id, cluster


@pytest.fixture
def disk(tmp_path: Path) -> Iterator[Disk]:
    disk = Disk(tmp_path)
    yield disk
    for node in disk.nodes:
        node.close()


def withdraw(node: DiskNode, space_id: str) -> None:
    node.fs.write_text(space_id, PATH, "{}")
    node.fs.remove(space_id, PATH)


def trashed_text(node: DiskNode, space_id: str) -> str:
    (row,) = node.fs.trash(space_id)
    return node.fs.read_text(space_id, f"id:{node.fs.restore(space_id, f'id:{row.node_id}').node_id}")[0]


def failing_compact(monkeypatch: pytest.MonkeyPatch) -> None:
    def compact(_store: Any, _doc_id: str, _state: bytes | None = None) -> None:
        raise OSError("injected")

    monkeypatch.setattr(FileStateStore, "compact", compact)


@pytest.mark.parametrize("order", ["published", "tree-first"])
def test_a_withdrawn_document_leaves_no_old_text_on_either_side(disk: Disk, order: str) -> None:
    a, b, space_id, cluster = disk.pair()
    withdraw(a, space_id)
    assert not a.on_disk(space_id)
    assert b.on_disk(space_id)

    if order == "published":
        cluster.deliver()
    else:
        cluster.settle()

    assert not b.on_disk(space_id)
    assert trashed_text(b, space_id) == "{}"


def test_a_member_that_edited_offline_is_cleaned_too(disk: Disk) -> None:
    a, b, space_id, cluster = disk.pair()
    withdraw(a, space_id)
    b.fs.write_text(space_id, PATH, "offline edit")
    assert b.on_disk(space_id)

    cluster.settle()

    assert not a.on_disk(space_id)
    assert not b.on_disk(space_id)
    assert trashed_text(a, space_id) != "{}"


def test_an_interrupted_compaction_is_made_up_when_the_space_opens(
    disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = disk.node("a")
    space_id = a.fs.create_space("team").space_id
    a.fs.write_text(space_id, PATH, OLD)
    with monkeypatch.context() as patch:
        failing_compact(patch)
        withdraw(a, space_id)
        assert "orgfs.state.compact-failed" in a.events
        a = disk.reopen(a, space_id)
        assert a.on_disk(space_id)

    a = disk.reopen(a, space_id)

    assert not a.on_disk(space_id)
    assert trashed_text(a, space_id) == "{}"


def test_a_large_removal_is_finished_by_later_openings(disk: Disk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commit_module, "DELETED_COMPACTIONS", 2)
    a = disk.node("a")
    space_id = a.fs.create_space("team").space_id
    a.fs.mkdir(space_id, "dir")
    doc_ids = []
    for index in range(5):
        a.fs.write_text(space_id, f"dir/{index}", OLD)
        doc_ids.append(doc_id_of(a.fs, space_id, f"dir/{index}"))
    a.fs.write_text(space_id, "kept", OLD)
    kept = doc_id_of(a.fs, space_id, "kept")

    a.fs.remove(space_id, "dir")
    left = [a.with_records(space_id, doc_ids)]
    for _ in range(3):
        a = disk.reopen(a, space_id)
        left.append(a.with_records(space_id, doc_ids))

    assert left == [3, 1, 0, 0]
    assert a.with_records(space_id, [kept]) == 1


def test_an_ordinary_deleted_file_is_restored_with_its_last_text(disk: Disk) -> None:
    a = disk.node("a")
    space_id = a.fs.create_space("team").space_id
    a.fs.write_text(space_id, "note", OLD)
    a.fs.write_text(space_id, "note", "last text")
    doc_id = doc_id_of(a.fs, space_id, "note")
    assert a.with_records(space_id, [doc_id]) == 1

    a.fs.remove(space_id, "note")

    assert a.with_records(space_id, [doc_id]) == 0
    a = disk.reopen(a, space_id)
    assert trashed_text(a, space_id) == "last text"
