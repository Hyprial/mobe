# Decisions (slice #1667, design group-share-incremental §2.1, §2.5):
# - A remote message is two updates, tree and content, in either order of
#   interest: each names the path, so a reader that saw "pending" reads again.
# - ``_tree_change_events`` skips a birth that waits for its content, so the
#   tree projection records those nodes itself.
"""What an accepted remote update reports to a document watch."""

from __future__ import annotations

from typing import Iterator

import pytest

from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node, doc_id_of

from .support import Feed, create, group, update


class Pair:
    def __init__(self) -> None:
        self.a = Node(OWNER, "node-a")
        self.space_id = self.a.fs.create_space("team").space_id
        self.a.fs.mkdir(self.space_id, "conversations")
        create(self.a.fs, self.space_id, group("g1"), a="1")
        self.b = clone_node(self.a, self.space_id, OWNER, "node-b")
        self.cluster = Cluster(self.space_id, [self.a, self.b])
        self.feed = Feed(self.b.fs)

    def send(self, doc_id: str) -> None:
        """Bring one document of ``a`` to ``b`` and nothing else."""

        mine, theirs = self.cluster.host(self.b), self.cluster.host(self.a)
        local = mine.read_vectors((doc_id,))[doc_id]
        found = theirs.read_update(doc_id, local)
        assert found is not None
        mine.apply_remote(doc_id, found[0], found[1], "node-a")


@pytest.fixture
def pair() -> Iterator[Pair]:
    made = Pair()
    yield made
    made.a.close()
    made.b.close()


def test_a_remote_write_names_its_path_for_the_tree_and_for_the_content(pair: Pair) -> None:
    doc_id = doc_id_of(pair.a.fs, pair.space_id, group("g1"))
    update(pair.a.fs, pair.space_id, group("g1"), a="1", b="2")
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g1")})]
    pair.send(doc_id)
    assert pair.feed.take() == [frozenset({group("g1")})]
    update(pair.a.fs, pair.space_id, group("g1"), b="2")
    pair.send("tree")
    pair.send(doc_id)
    assert pair.feed.take() == [frozenset({group("g1")})] * 2


def test_a_remote_birth_is_named_before_and_after_its_content(pair: Pair) -> None:
    create(pair.a.fs, pair.space_id, group("g2"), a="1")
    doc_id = doc_id_of(pair.a.fs, pair.space_id, group("g2"))
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g2")})]
    pair.a.fs.move(pair.space_id, group("g2"), group("g3"))
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g2"), group("g3")})]
    pair.send(doc_id)
    assert pair.feed.take() == [frozenset({group("g3")})]


def test_a_remote_move_delete_and_restore_name_both_paths(pair: Pair) -> None:
    node_id = pair.a.fs.stat(pair.space_id, group("g1")).node_id
    pair.a.fs.move(pair.space_id, group("g1"), group("g2"))
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g1"), group("g2")})]
    pair.a.fs.remove(pair.space_id, group("g2"))
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g2")})]
    pair.a.fs.restore(pair.space_id, f"id:{node_id}")
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g2")})]
    pair.a.fs.remove(pair.space_id, group("g2"), permanent=True)
    pair.send("tree")
    assert pair.feed.take() == [frozenset({group("g2")})]


def test_a_remote_change_of_a_parent_directory_reports_all(pair: Pair) -> None:
    node_id = pair.a.fs.stat(pair.space_id, "conversations").node_id
    pair.a.fs.move(pair.space_id, "conversations", "archive")
    pair.send("tree")
    assert pair.feed.take() == [None]
    pair.a.fs.move(pair.space_id, "archive", "conversations")
    pair.send("tree")
    assert pair.feed.take() == [None]
    pair.a.fs.remove(pair.space_id, "conversations")
    pair.send("tree")
    assert pair.feed.take() == [None]
    pair.a.fs.restore(pair.space_id, f"id:{node_id}")
    pair.send("tree")
    assert pair.feed.take() == [None]
    pair.a.fs.remove(pair.space_id, "conversations", permanent=True)
    pair.send("tree")
    assert pair.feed.take() == [None]


def test_a_remote_member_change_reports_all_and_a_repeated_update_reports_nothing(pair: Pair) -> None:
    pair.a.fs.invite(pair.space_id, "user:bob", "ro")
    pair.send("meta")
    assert pair.feed.take() == [None]
    pair.send("meta")
    pair.send("tree")
    assert pair.feed.take() == []


def test_a_remote_change_elsewhere_reports_nothing(pair: Pair) -> None:
    pair.a.fs.write_text(pair.space_id, "notes.txt", "hello")
    pair.send("tree")
    pair.send(doc_id_of(pair.a.fs, pair.space_id, "notes.txt"))
    assert pair.feed.take() == []
