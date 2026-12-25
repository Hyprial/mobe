# Decision record (#2202, design org-agent-list-from-cells §2.3.1):
# - The files are searched for the raw bytes of the old text.  Every case that
#   ends in "not found" first finds the text, or it would prove nothing.
# - The nodes use the real file store; synchronisation is the in-process
#   ``Cluster``.  The two orders of arrival are applied frame by frame: the
#   deletion last, as published, and the ``{}`` content last.
# - A deletion and an edit made apart write the same tree row, and the higher
#   Yjs client id wins.  The ids are random, so the two cases fix their order.
#   When the edit wins the document is not deleted, and nothing is compacted
#   until it is deleted again.
"""A deleted document is compacted, so its overwritten text leaves the disk."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import commit as commit_module
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import registry as registry_module
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted
from mobe.core.edge.adapters.storage.replicated_spaces.state import FileStateStore
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths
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


@pytest.mark.parametrize("last", ["deletion", "content"])
def test_a_withdrawn_document_leaves_no_old_text_on_either_side(disk: Disk, last: str) -> None:
    a, b, space_id, cluster = disk.pair()
    doc_id = doc_id_of(a.fs, space_id, PATH)
    withdraw(a, space_id)
    assert not a.on_disk(space_id)
    frames = cluster.take()
    assert [frame[1] for frame in frames] == ["tree", doc_id, "tree"]
    if last == "content":
        frames = [frames[0], frames[2], frames[1]]

    for sender, target, update, vector in frames:
        assert b.on_disk(space_id)
        outcome = cluster.host(b).apply_remote(target, update, vector, sender)  # type: ignore[arg-type]
        assert isinstance(outcome, Accepted)

    assert not b.on_disk(space_id)
    assert trashed_text(b, space_id) == "{}"


def fix_client_ids(monkeypatch: pytest.MonkeyPatch, step: int) -> None:
    """Every node opened later gets a higher (1) or lower (-1) client id."""

    ids = count(1 << 40, step)
    monkeypatch.setattr(registry_module, "new_client_id", lambda: next(ids))


def test_an_offline_edit_that_wins_keeps_the_document_until_it_is_deleted_again(
    disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The edit shares no character with the old text or ``{}``: a write is compared by
    character, and shared ones would split it into parts that no search finds on disk."""

    edit = "KEEP_ME"
    assert not set(edit) & set(f"{OLD} first second {{}}")
    fix_client_ids(monkeypatch, 1)
    a, b, space_id, cluster = disk.pair()
    withdraw(a, space_id)
    b.fs.write_text(space_id, PATH, edit)

    cluster.settle()

    kept = [node.fs.read_text(space_id, PATH)[0] for node in (a, b)]
    assert kept[0] == kept[1] and kept[0] not in ("", "{}")
    assert a.fs.trash(space_id) == b.fs.trash(space_id) == ()
    assert b.on_disk(space_id)
    assert a.on_disk(space_id, edit) and b.on_disk(space_id, edit)

    withdraw(a, space_id)
    cluster.settle()

    for node in (a, b):
        assert not node.on_disk(space_id)
        assert not node.on_disk(space_id, edit)
    assert trashed_text(b, space_id) == "{}"


def test_a_member_that_edited_offline_is_cleaned_and_keeps_merging(
    disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    fix_client_ids(monkeypatch, -1)
    a, b, space_id, cluster = disk.pair()
    withdraw(a, space_id)
    b.fs.write_text(space_id, PATH, "offline edit")
    assert b.on_disk(space_id)

    cluster.settle()

    assert not a.on_disk(space_id)
    assert not b.on_disk(space_id)
    merged = trashed_text(a, space_id)
    assert merged not in ("", "{}")
    cluster.settle()
    assert b.fs.read_text(space_id, PATH)[0] == merged

    a, b = disk.reopen(a, space_id), disk.reopen(b, space_id)
    cluster = Cluster(space_id, [a, b])  # type: ignore[list-item]
    assert [node.fs.read_text(space_id, PATH)[0] for node in (a, b)] == [merged, merged]
    a.fs.write_text(space_id, PATH, f"<A>{merged}")
    b.fs.write_text(space_id, PATH, f"{merged}<B>")
    cluster.settle()
    assert [node.fs.read_text(space_id, PATH)[0] for node in (a, b)] == [f"<A>{merged}<B>"] * 2


def test_a_deletion_that_arrives_during_a_join_is_compacted_before_the_space_is_readable(disk: Disk) -> None:
    """The compaction holds the space itself, so the refusal of calls by id does not stop it."""

    a, joiner = disk.node("a"), disk.node("joiner", MEMBER)
    space_id = a.fs.create_space("team").space_id
    a.fs.invite(space_id, MEMBER, "rw")
    a.fs.write_text(space_id, PATH, OLD)
    joiner.fs.begin_join(space_id)
    cluster = Cluster(space_id, [a, joiner])  # type: ignore[list-item]
    cluster.settle()
    assert joiner.on_disk(space_id)

    withdraw(a, space_id)
    cluster.settle()

    assert not joiner.on_disk(space_id)
    with pytest.raises(OrgFsError) as refused:
        joiner.fs.trash(space_id)
    assert (refused.value.code, (refused.value.details or {}).get("reason")) == ("unavailable", "joining")
    joiner.fs.complete_join(space_id)
    assert trashed_text(joiner, space_id) == "{}"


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


def test_a_stop_between_the_new_state_and_the_truncation_loses_nothing(
    disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = disk.node("a")
    space_id = a.fs.create_space("team").space_id
    a.fs.write_text(space_id, PATH, OLD)
    a.fs.write_text(space_id, PATH, "last text")
    doc_id = doc_id_of(a.fs, space_id, PATH)
    stopped: list[str] = []

    def before(_ops: FileOps, step: str) -> None:
        if step == "delta.compact-truncate":
            stopped.append(step)
            raise OSError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(FileOps, "before", before)
        a.fs.remove(space_id, PATH)
    state, _delta = document_paths(a.root / space_id, doc_id)
    assert stopped and state.exists()
    assert a.with_records(space_id, [doc_id]) == 1 and a.on_disk(space_id)

    a = disk.reopen(a, space_id)

    assert not a.on_disk(space_id)
    assert trashed_text(a, space_id) == "last text"


def test_a_failed_document_is_tried_once_per_commit(disk: Disk, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, space_id, cluster = disk.pair()
    doc_id = doc_id_of(a.fs, space_id, PATH)
    withdraw(a, space_id)
    row, content, deletion = cluster.take()
    for sender, target, update, vector in (row, deletion):
        outcome = cluster.host(b).apply_remote(target, update, vector, sender)  # type: ignore[arg-type]
        assert isinstance(outcome, Accepted)
    assert b.fs.trash(space_id)
    tried: list[str] = []

    def compact(_store: Any, target: str, _state: bytes | None = None) -> None:
        tried.append(target)
        raise OSError("injected")

    monkeypatch.setattr(FileStateStore, "needs_compaction", lambda _store, target: target == doc_id)
    monkeypatch.setattr(FileStateStore, "compact", compact)

    sender, target, update, vector = content
    outcome = cluster.host(b).apply_remote(target, update, vector, sender)  # type: ignore[arg-type]

    assert isinstance(outcome, Accepted)
    assert tried == [doc_id]


def removed_folder(disk: Disk, count: int) -> tuple[DiskNode, str, list[str]]:
    a = disk.node("a")
    space_id = a.fs.create_space("team").space_id
    a.fs.mkdir(space_id, "dir")
    doc_ids = []
    for index in range(count):
        a.fs.write_text(space_id, f"dir/{index}", OLD)
        doc_ids.append(doc_id_of(a.fs, space_id, f"dir/{index}"))
    a.fs.write_text(space_id, "kept", OLD)
    a.fs.remove(space_id, "dir")
    return a, space_id, doc_ids


def test_a_used_up_time_budget_stops_after_one_document(disk: Disk, monkeypatch: pytest.MonkeyPatch) -> None:
    looked: list[str] = []
    real = FileStateStore.has_records

    def has_records(store: FileStateStore, doc_id: str) -> bool:
        looked.append(doc_id)
        return real(store, doc_id)

    monkeypatch.setattr(commit_module, "DELETED_COMPACTION_SECONDS", 0.0)
    a, space_id, doc_ids = removed_folder(disk, 3)
    assert a.with_records(space_id, doc_ids) == 2
    with monkeypatch.context() as patch:
        patch.setattr(FileStateStore, "has_records", has_records)
        a = disk.reopen(a, space_id)
    assert len(looked) == 1

    monkeypatch.setattr(commit_module, "DELETED_COMPACTION_SECONDS", 60.0)
    a = disk.reopen(a, space_id)
    assert a.with_records(space_id, doc_ids) == 0


def test_a_large_removal_is_finished_by_later_openings(disk: Disk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commit_module, "DELETED_COMPACTIONS", 2)
    monkeypatch.setattr(commit_module, "DELETED_COMPACTION_SECONDS", 60.0)
    a, space_id, doc_ids = removed_folder(disk, 5)
    kept = doc_id_of(a.fs, space_id, "kept")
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
