# Decisions (slice #1667, design group-share-incremental §2.1, §6.1):
# - The ledger is separate from ``DocRegistry.touched``: a vector read feeds
#   ``touched``, so it must not make a later unrelated command report a path.
# - Every message changes the tree document.  An ordinary write must therefore
#   name its path and never report "all".
# - A purge that is resumed opens its space with ``_load_space``, not with
#   ``load_space``, so the notice of an opened space is tested for both.
"""What a local command reports to a document watch."""

from __future__ import annotations

from typing import Any, Callable, Iterator

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.runtime.ports import DocumentChanges
from tests.daemon.orgfs.coordinator.support import OWNER, Node, copy_backing, doc_id_of
from tests.daemon.orgfs.space_reads.support import ParkedNode, SpaceLockProbe, bounded, start

from .support import Feed, create, group, update


@pytest.fixture
def node() -> Iterator[Node]:
    made = ParkedNode(OWNER, "node-a")
    yield made
    made.stores.release.set()
    made.close()


@pytest.fixture
def space_id(node: Node) -> str:
    made = node.fs.create_space("team").space_id
    node.fs.mkdir(made, "conversations")
    return made


def test_the_facade_declares_the_capability(node: Node) -> None:
    assert isinstance(node.fs, DocumentChanges)


def test_a_block_write_reports_exactly_its_path_under_the_space_lock(node: Node, space_id: str) -> None:
    feed = Feed(node.fs, probe=SpaceLockProbe(node.fs, space_id))
    create(node.fs, space_id, group("g1"), a="1")
    assert feed.take() == [frozenset({group("g1")})]
    update(node.fs, space_id, group("g1"), a="1", b="2")
    assert feed.take() == [frozenset({group("g1")})]
    update(node.fs, space_id, group("g1"), b="2")
    assert feed.take() == [frozenset({group("g1")})]
    assert feed.held == [True, True, True]


def test_a_path_outside_the_prefix_reports_nothing(node: Node, space_id: str) -> None:
    feed = Feed(node.fs)
    node.fs.write_text(space_id, "notes.txt", "hello")
    node.fs.mkdir(space_id, "cells")
    node.fs.move(space_id, "notes.txt", "cells/notes.txt")
    assert feed.take() == []


def test_a_vector_read_does_not_make_a_later_command_report(node: Node, space_id: str) -> None:
    create(node.fs, space_id, group("g1"), a="1")
    doc_id = doc_id_of(node.fs, space_id, group("g1"))
    feed = Feed(node.fs)
    registry = node.fs._registry(space_id)
    registry.vectors = type(registry.vectors)()
    node.fs.sync_host(space_id).read_vectors((doc_id,))
    assert doc_id in registry.touched
    node.fs.write_text(space_id, "notes.txt", "hello")
    assert feed.take() == []


def test_reads_and_refused_writes_report_nothing(node: Node, space_id: str) -> None:
    create(node.fs, space_id, group("g1"), a="1")
    feed = Feed(node.fs)
    node.fs.read_text(space_id, group("g1"))
    node.fs.listdir(space_id, "conversations", recursive=False)
    with pytest.raises(OrgFsError):
        create(node.fs, space_id, group("g1"), a="2")
    update(node.fs, space_id, group("g1"), a="1")
    assert feed.take() == []


def test_a_move_a_delete_and_a_restore_report_the_old_and_the_new_path(node: Node, space_id: str) -> None:
    create(node.fs, space_id, group("g1"), a="1")
    feed = Feed(node.fs)
    node.fs.move(space_id, group("g1"), group("g2"))
    assert feed.take() == [frozenset({group("g1"), group("g2")})]
    node_id = node.fs.stat(space_id, group("g2")).node_id
    node.fs.remove(space_id, group("g2"))
    assert feed.take() == [frozenset({group("g2")})]
    node.fs.restore(space_id, f"id:{node_id}")
    assert feed.take() == [frozenset({group("g2")})]
    node.fs.move(space_id, group("g2"), "elsewhere.jsonl")
    assert feed.take() == [frozenset({group("g2")})]
    node.fs.move(space_id, "elsewhere.jsonl", group("g3"))
    assert feed.take() == [frozenset({group("g3")})]
    node.fs.remove(space_id, group("g3"), permanent=True)
    assert feed.take() == [frozenset({group("g3")})]


def test_a_change_of_a_parent_directory_judges_the_whole_subtree_again(node: Node, space_id: str) -> None:
    for name in ("g1", "g2"):
        create(node.fs, space_id, group(name), a="1")
    node_id = node.fs.stat(space_id, "conversations").node_id
    feed = Feed(node.fs)
    node.fs.move(space_id, "conversations", "archive")
    assert feed.take() == [None]
    node.fs.move(space_id, "archive", "conversations")
    assert feed.take() == [None]
    node.fs.remove(space_id, "conversations")
    assert feed.take() == [None]
    node.fs.restore(space_id, f"id:{node_id}")
    assert feed.take() == [None]
    node.fs.remove(space_id, "conversations", permanent=True)
    assert feed.take() == [None]


def _create_space(node: Node, _space_id: str) -> Any:
    return node.fs.create_space("another")


def _join(node: Node, _space_id: str) -> Any:
    return node.fs.begin_join("11111111-1111-4111-8111-111111111111")


@pytest.mark.parametrize(
    "operation",
    [
        lambda node, space_id: node.fs.invite(space_id, "user:bob", "ro"),
        lambda node, space_id: node.fs.update_space_meta(space_id, {"kind": "org"}),
        _create_space,
        _join,
    ],
    ids=["invite", "meta", "create-space", "begin-join"],
)
def test_members_metadata_and_an_opened_space_report_all_before_the_call_returns(
    node: Node, space_id: str, operation: Callable[[Node, str], Any]
) -> None:
    feed = Feed(node.fs)
    operation(node, space_id)
    assert feed.take() == [None]


@pytest.mark.parametrize("opened_by", ["load_space", "_load_space"])
def test_opening_a_stored_space_reports_all_once(node: Node, space_id: str, opened_by: str) -> None:
    create(node.fs, space_id, group("g1"), a="1")
    peer = ParkedNode(OWNER, "node-b")
    try:
        peer.stores.backings[space_id] = copy_backing(node.backing(space_id))
        feed = Feed(peer.fs)
        getattr(peer.fs, opened_by)(space_id)
        assert feed.take() == [None]
        getattr(peer.fs, opened_by)(space_id)
        assert feed.take() == []
        update(peer.fs, space_id, group("g1"), a="2")
        assert feed.take() == [frozenset({group("g1")})]
    finally:
        peer.close()


def test_nothing_is_reported_while_the_commit_is_parked(node: Node, space_id: str) -> None:
    feed = Feed(node.fs)
    node.stores.park()
    writer, written = start(lambda: create(node.fs, space_id, group("g1"), a="1"))
    assert node.stores.parked.wait(5.0)
    parked = feed.take()
    node.stores.release.set()
    writer.join(5.0)
    assert written.done and parked == []
    assert feed.take() == [frozenset({group("g1")})]


def test_a_notice_comes_after_the_text_is_published(node: Node, space_id: str) -> None:
    create(node.fs, space_id, group("g1"), a="1")
    node.fs.read_text(space_id, group("g1"))
    seen: list[Any] = []

    def sink(_space_id: str, _paths: frozenset[str] | None) -> None:
        seen.append(bounded(lambda: node.fs.read_text(space_id, group("g1"))[0]).value)

    node.fs.watch_documents("conversations/", sink)
    update(node.fs, space_id, group("g1"), a="2")
    assert seen == ['{"a":"2"}']


def test_a_raising_sink_fails_no_write_and_is_told_to_look_at_everything(node: Node, space_id: str) -> None:
    calls: list[frozenset[str] | None] = []
    failing = {"times": 1}

    def sink(_space_id: str, paths: frozenset[str] | None) -> None:
        calls.append(paths)
        if failing["times"]:
            failing["times"] -= 1
            raise RuntimeError("sink failed on purpose")

    node.fs.watch_documents("conversations/", sink)
    other = Feed(node.fs)
    create(node.fs, space_id, group("g1"), a="1")
    assert calls == [frozenset({group("g1")}), None]
    assert other.take() == [frozenset({group("g1")})]
    calls.clear()
    failing["times"] = 2
    create(node.fs, space_id, group("g2"), a="1")
    assert calls == [frozenset({group("g2")}), None]
    calls.clear()
    create(node.fs, space_id, group("g3"), a="1")
    assert calls == [None]
    calls.clear()
    create(node.fs, space_id, group("g4"), a="1")
    assert calls == [frozenset({group("g4")})]


def test_a_closed_watch_hears_nothing_more(node: Node, space_id: str) -> None:
    feed = Feed(node.fs)
    feed.watch.close()
    feed.watch.close()
    create(node.fs, space_id, group("g1"), a="1")
    assert feed.take() == []


def test_an_abandoned_join_leaves_nothing_behind_in_the_watch(node: Node, space_id: str) -> None:
    joining = "11111111-1111-4111-8111-111111111111"
    calls: list[tuple[str, frozenset[str] | None]] = []

    def sink(space: str, paths: frozenset[str] | None) -> None:
        calls.append((space, paths))
        if space == joining:
            raise RuntimeError("sink failed on purpose")

    watch = node.fs.watch_documents("conversations/", sink)
    state = {key: value for key, value in vars(watch).items() if key != "_feed"}
    node.fs.begin_join(joining)
    assert calls == [(joining, None)] * 2
    assert node.fs.abandon_join(joining)
    assert {key: value for key, value in vars(watch).items() if key != "_feed"} == state
    assert joining not in node.fs._registries
    calls.clear()
    create(node.fs, space_id, group("g1"), a="1")
    assert calls == [(space_id, frozenset({group("g1")}))]


def test_a_failed_join_reports_nothing(node: Node, space_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_space_id: str, _create: bool) -> Any:
        raise OSError("the store stays closed on purpose")

    feed = Feed(node.fs)
    monkeypatch.setattr(node.fs, "_store_factory", refuse)
    with pytest.raises(OSError):
        node.fs.begin_join("11111111-1111-4111-8111-111111111111")
    create(node.fs, space_id, group("g1"), a="1")
    assert feed.take() == [frozenset({group("g1")})]


def test_a_failure_to_record_fails_no_write_and_reports_all(
    node: Node, space_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any) -> None:
        raise RuntimeError("recording failed on purpose")

    feed = Feed(node.fs)
    before = node.fs._registry(space_id).changes.generation
    monkeypatch.setattr(node.fs, "_add_paths", refuse)
    create(node.fs, space_id, group("g1"), a="1")
    assert feed.take() == [None]
    assert node.fs._registry(space_id).changes.generation > before
