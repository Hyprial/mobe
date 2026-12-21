# Decisions (slice #1550, design gui-polls-and-write-locks §B.5.1):
# - A space whose owner is not a ``user:`` identity cannot give a node its URI.
#   A local write is refused before it touches anything, so ``invalid-argument``
#   is an ordinary failure that is proven not written.
# - Files are written first and the owner is swapped in memory afterwards, so
#   that every kind of local write has something to act on.
# - One space has one owner.  The batch case swaps it for one command only, to
#   show that a refused member leaves the rest of its batch alone.
# - Remote updates and start-up are not checked: a remote update to such a space
#   is saved and then raises, as it did before this check.
"""Local writes to a space whose owner is not a user are refused, unsaved."""

from __future__ import annotations

import dataclasses
import shutil

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.orgfs.batch_commit.support import Gate, Steps

BAD = "legacy-owner"
WRITES = {
    "write": lambda fs, space: fs.write_text(space, "a.md", "new"),
    "stored": lambda fs, space: fs.write_text_stored(space, "a.md", "new"),
    "create": lambda fs, space: fs.write_text(space, "new.md", "new"),
    "bytes": lambda fs, space: fs.write_bytes(space, "new.bin", b"new"),
    "mkdir": lambda fs, space: fs.mkdir(space, "dir"),
    "move": lambda fs, space: fs.move(space, "a.md", "moved.md"),
    "remove": lambda fs, space: fs.remove(space, "a.md"),
    "purge": lambda fs, space: fs.remove(space, "a.md", permanent=True),
    "restore": lambda fs, space: fs.restore(space, "id:" + _gone(fs, space)),
}


def _gone(facade, space):
    return next(node.node_id for node in facade._spaces[space].nodes.values() if node.name == "gone.md")


def _swap(facade, space, owner):
    item = facade._spaces[space]
    before, item.info = item.info, dataclasses.replace(item.info, owner=owner)
    return before.owner


def _tree(facade, space):
    nodes = facade._spaces[space].nodes.values()
    return sorted((node.node_id, node.name, node.parent, node.kind, node.deleted, node.version) for node in nodes)


@pytest.fixture
def opened(tmp_path, runtime):
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("owner").space_id
    for name in ("a.md", "b.md", "gate.md", "gone.md"):
        facade.write_text(space, name, "old")
    facade.remove(space, "gone.md")
    return facade, space


def _files(tmp_path):
    return {
        str(path): path.read_bytes() for path in sorted((tmp_path / "home").rglob("*"))
        if path.is_file() and (path.parent.name in ("docs", "blobs") or path.name.startswith("batch."))
    }


@pytest.mark.parametrize("kind", WRITES)
def test_a_local_write_is_refused_with_nothing_on_disk(tmp_path, opened, monkeypatch, kind) -> None:
    facade, space = opened
    owner = _swap(facade, space, BAD)
    tree, files = _tree(facade, space), _files(tmp_path)
    assert files
    steps = Steps(monkeypatch)
    with pytest.raises(OrgFsError) as raised:
        WRITES[kind](facade, space)
    assert raised.value.code == "invalid-argument"
    assert "space owner is not a user: identity" in str(raised.value)
    assert steps.names == [] and _files(tmp_path) == files
    assert _tree(facade, space) == tree
    _swap(facade, space, owner)
    WRITES[kind](facade, space)


def test_a_refused_member_leaves_its_batch_alone(opened, monkeypatch) -> None:
    facade, space = opened
    steps = Steps(monkeypatch)
    gate = Gate(facade, space)
    real = facade._execute_space_operation

    def execute(operation):
        if getattr(operation, "node", None) != "bad.md":
            return real(operation)
        owner = _swap(facade, space, BAD)
        try:
            return real(operation)
        finally:
            _swap(facade, space, owner)

    facade._execute_space_operation = execute
    first, bad, last = outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "A"),
        lambda: facade.write_text(space, "bad.md", "no"),
        lambda: facade.write_text(space, "b.md", "B"),
    ])
    gate.open(outcomes)
    assert first.error is last.error is None
    assert bad.error.code == "invalid-argument"
    assert steps.count("pending.write") == 2, "the gate's write and one batch"
    assert facade.read_text(space, "a.md")[0] == "A" and facade.read_text(space, "b.md")[0] == "B"
    assert "bad.md" not in {node.name for node in facade.listdir(space, "")}


def test_a_remote_update_and_a_restart_are_not_checked(tmp_path, runtime) -> None:
    origin = runtime(tmp_path / "origin", node="node-origin", author=BAD).facade
    space = origin.create_space("legacy").space_id
    shutil.copytree(tmp_path / "origin", tmp_path / "home")
    peer = runtime(tmp_path / "home", node="node-peer", author=BAD)
    source, target = origin.sync_host(space), peer.facade.sync_host(space)
    good = _swap(origin, space, "user:batch")
    origin.mkdir(space, "dir")
    _swap(origin, space, good)
    update, vector = source.read_update("tree", target.read_vectors(("tree",))["tree"])
    with pytest.raises(OrgFsError, match="space owner is not a user: identity"):
        target.apply_remote("tree", update, vector, "node-origin")
    assert "dir" in {node.name for node in peer.facade._spaces[space].nodes.values()}
    peer.close()
    again = runtime(tmp_path / "home", node="node-peer", author=BAD).facade
    assert [info.space_id for info in again.spaces()] == [space]
    assert "dir" in {node.name for node in again._spaces[space].nodes.values()}
