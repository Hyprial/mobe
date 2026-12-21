# Decisions (#1550 round 3, commit outcome rule):
# - The rule reopens the store after every exception that leaves ``commit``.
#   A reopen clears the registry's coverage table, so these cases show that a
#   remote document still waiting for something is asked for again afterwards.
# - The reopen is caused by a real broken commit (``commit.after``), not by
#   calling the recovery directly, and each case asserts that it happened.
# - What the local command answers is not judged here.
"""Remote work that waits for something survives a store reopen."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Pending
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node, doc_id_of

ALICE = "user:alice"


@pytest.fixture
def pair():
    owner = Node(OWNER, "node-owner")
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, ALICE, "rw")
    alice = clone_node(owner, space_id, ALICE, "node-alice")
    yield Cluster(space_id, [owner, alice]), owner, alice, space_id
    owner.close()
    alice.close()


def _break_and_reopen(node: Node, space_id: str) -> None:
    registry = node.fs._registry(space_id)
    broken = registry.store
    broken.fail_next("commit.after")
    try:
        node.fs.mkdir(space_id, "unrelated")
    except OrgFsError:
        pass
    assert registry.store is not broken, "the store was never reopened"


def test_content_that_has_not_arrived_is_still_requested_after_a_reopen(pair) -> None:
    cluster, owner, alice, space_id = pair
    alice.fs.write_text(space_id, "new.md", "hello")
    doc_id = doc_id_of(alice.fs, space_id, "new.md")
    host = cluster.host(owner)
    for _sender, frame_doc, update, vector in cluster.take():
        if frame_doc == "tree":
            host.apply_remote(frame_doc, update, vector, "node-alice")
    assert host.pending_content(10) == (doc_id,)

    _break_and_reopen(owner, space_id)

    assert host.pending_content(10) == (doc_id,)
    cluster.pull(owner, alice)
    assert owner.fs.read_text(space_id, "new.md")[0] == "hello"
    assert host.pending_content(10) == ()


def test_an_update_without_its_predecessor_is_fetched_whole_after_a_reopen(pair) -> None:
    cluster, owner, alice, space_id = pair
    alice.fs.write_text(space_id, "first.md", "1")
    cluster.drop_all()
    alice.fs.write_text(space_id, "second.md", "2")
    host = cluster.host(owner)
    outcomes = [
        host.apply_remote(doc_id, update, vector, "node-alice")
        for _sender, doc_id, update, vector in cluster.take()
        if doc_id == "tree"
    ]
    assert outcomes == [Pending("dependency")]

    _break_and_reopen(owner, space_id)

    cluster.pull(owner, alice)
    cluster.pull(owner, alice)
    assert [owner.fs.read_text(space_id, name)[0] for name in ("first.md", "second.md")] == ["1", "2"]
