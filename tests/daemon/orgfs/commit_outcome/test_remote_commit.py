# Decisions (slice #1550, design gui-polls-and-write-locks §B.5.1, remote updates):
# - A second node is a runtime opened on a copy of the first home, so both use
#   the file store.  Tree updates are handed over directly, with no mesh.
# - ``mkdir`` arrives as one append and ``delete`` as a batch with a delete, so
#   both commit paths are covered.  Every fault must fire.
# - ``Accepted`` is right only for a saved update; anything else is ``Pending``,
#   and handing the same update over again must finish the work.
# - The frontier repair is the only second commit any command makes: a content
#   update that meets a concurrent local edit is saved, then the tree row is
#   repaired.  A failed repair never changes the answer for the saved update.
# - Admission refuses an update that does not advance the state vector, so an
#   unchanged vector after a rebuild means that the update was not saved.
# - A reopen clears the coverage table, so two cases on the memory store show
#   that remote work which still waits for something is asked for again.  The
#   reopen is caused by a real broken commit, and each case asserts it.
"""A remote update follows the same commit outcome rule as a local write."""

from __future__ import annotations

import shutil

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted, Pending
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node, doc_id_of

APPEND = ("delta.write", "delta.fsync")
BEFORE = ("pending.write", "pending.fsync", "pending.rename")
AFTER = (
    "pending.fsync-dir", "delta.write", "delta.fsync",
    "doc.unlink-state", "doc.unlink-delta", "doc.fsync-dir",
    "pending.unlink", "pending.unlink-fsync-dir",
)
CASES = [
    *(("mkdir", step, False) for step in APPEND),
    *(("delete", step, False) for step in BEFORE),
    *(("delete", step, True) for step in AFTER),
]


def _tree(facade, space):
    return sorted((node.name, node.kind, node.version) for node in facade.listdir(space, ""))


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt], ids=["error", "interrupt"])
@pytest.mark.parametrize(("kind", "step", "saved"), CASES)
def test_a_remote_update_is_accepted_only_when_it_is_saved(
    tmp_path, runtime, monkeypatch, kind, step, saved, error,
) -> None:
    origin = runtime(tmp_path / "origin", node="node-origin")
    space = origin.facade.create_space("remote").space_id
    for name in ("a.md", "b.md"):
        origin.facade.write_text(space, name, "old")
    shutil.copytree(tmp_path / "origin", tmp_path / "home")
    facade = runtime(tmp_path / "home", node="node-peer").facade
    source, target = origin.facade.sync_host(space), facade.sync_host(space)
    before = _tree(facade, space)
    if kind == "mkdir":
        origin.facade.mkdir(space, "dir")
    else:
        origin.facade.remove(space, "a.md", permanent=True)
    update, vector = source.read_update("tree", target.read_vectors(("tree",))["tree"])

    fired = []

    def fail(_ops, current):
        if current == step and not fired:
            fired.append(step)
            raise error(f"injected at {step}")

    monkeypatch.setattr(FileOps, "before", fail)
    outcome = target.apply_remote("tree", update, vector, "node-origin")
    assert fired == [step]
    assert isinstance(outcome, Accepted if saved else Pending), outcome
    wanted = _tree(origin.facade, space)
    assert _tree(facade, space) == (wanted if saved else before)

    facade.mkdir(space, "later")
    facade.write_text(space, "b.md", "later")
    assert isinstance(target.apply_remote("tree", update, vector, "node-origin"), Accepted)
    names = {name for name, _kind, _version in wanted} | {"later"}
    assert {name for name, _kind, _version in _tree(facade, space)} == names
    shutil.copytree(tmp_path / "home", tmp_path / "check")
    fresh = runtime(tmp_path / "check", node="node-check").facade
    assert _tree(fresh, space) == _tree(facade, space)
    assert fresh.read_text(space, "b.md")[0] == "later"


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt], ids=["error", "interrupt"])
@pytest.mark.parametrize("step", APPEND)
def test_a_failed_second_commit_does_not_change_the_answer_for_the_first(
    tmp_path, runtime, monkeypatch, step, error,
) -> None:
    origin = runtime(tmp_path / "origin", node="node-origin")
    space = origin.facade.create_space("repair").space_id
    for name in ("a.md", "b.md"):
        origin.facade.write_text(space, name, "old\n")
    shutil.copytree(tmp_path / "origin", tmp_path / "home")
    facade = runtime(tmp_path / "home", node="node-peer").facade
    source, target = origin.facade.sync_host(space), facade.sync_host(space)
    doc_id = facade.stat(space, "a.md").doc_id
    facade.write_text(space, "a.md", "old\npeer\n")
    origin.facade.write_text(space, "a.md", "origin\nold\n")
    update, vector = source.read_update(doc_id, target.read_vectors((doc_id,))[doc_id])

    calls, fired = [], []

    def fail(_ops, current):
        calls.append(current)
        if current == step and calls.count(step) == 2 and not fired:
            fired.append(step)
            raise error(f"injected at {step}")

    monkeypatch.setattr(FileOps, "before", fail)
    outcome = target.apply_remote(doc_id, update, vector, "node-origin")
    assert fired == [step]
    assert isinstance(outcome, Accepted), outcome
    merged = "origin\nold\npeer\n"
    assert facade.read_text(space, "a.md")[0] == merged

    facade.mkdir(space, "later")
    facade.write_text(space, "b.md", "later")
    shutil.copytree(tmp_path / "home", tmp_path / "check")
    fresh = runtime(tmp_path / "check", node="node-check").facade
    assert _tree(fresh, space) == _tree(facade, space)
    assert fresh.read_text(space, "a.md")[0] == merged
    assert fresh.read_text(space, "b.md")[0] == "later"


def _rows(facade, space, cursor):
    return sorted((event.kind, event.node.name) for event in facade.changes_since(space, "*", cursor))


@pytest.mark.parametrize(("kind", "steps", "wanted"), [
    ("mkdir", ("delta.fsync", "delta.rollback-truncate"), [("created", "dir")]),
    ("content", ("delta.fsync", "delta.rollback-truncate"), [("modified", "a.md")]),
    ("birth", ("delta.fsync", "delta.rollback-unlink"), [("created", "new.md")]),
    ("rmdir", ("delta.fsync", "delta.rollback-truncate"), [("removed", "gone")]),
    ("delete", ("pending.unlink",), [("removed", "a.md")]),
])
def test_a_remote_change_that_survived_a_failed_commit_reaches_the_history_once(
    tmp_path, runtime, monkeypatch, kind, steps, wanted,
) -> None:
    origin = runtime(tmp_path / "origin", node="node-origin").facade
    space = origin.create_space("history").space_id
    for name in ("a.md", "b.md"):
        origin.write_text(space, name, "old\n")
    origin.mkdir(space, "gone")
    shutil.copytree(tmp_path / "origin", tmp_path / "home")
    facade = runtime(tmp_path / "home", node="node-peer").facade
    source, target = origin.sync_host(space), facade.sync_host(space)
    doc_id = "tree"
    if kind == "mkdir":
        origin.mkdir(space, "dir")
    elif kind == "delete":
        origin.remove(space, "a.md", permanent=True)
    elif kind == "rmdir":
        origin.remove(space, "gone", permanent=True)
    elif kind == "content":
        doc_id = origin.stat(space, "a.md").doc_id
        origin.write_text(space, "a.md", "old\nmore\n")
    else:
        origin.write_text(space, "new.md", "new\n")
        doc_id = origin.stat(space, "new.md").doc_id
        update, vector = source.read_update("tree", target.read_vectors(("tree",))["tree"])
        assert isinstance(target.apply_remote("tree", update, vector, "node-origin"), Accepted)
    cursor = facade.change_cursor(space)
    update, vector = source.read_update(doc_id, target.read_vectors((doc_id,))[doc_id])

    fired = []

    def fail(_ops, current):
        if current in steps and current not in fired:
            fired.append(current)
            raise OSError(f"injected at {current}")

    monkeypatch.setattr(FileOps, "before", fail)
    first = target.apply_remote(doc_id, update, vector, "node-origin")
    assert tuple(fired) == steps
    assert first == (Accepted() if kind == "delete" else Pending("dependency"))
    assert isinstance(target.apply_remote(doc_id, update, vector, "node-origin"), Accepted)
    assert _rows(facade, space, cursor) == wanted


@pytest.mark.parametrize("kind", ["mkdir", "delete"])
def test_a_projection_that_fails_after_the_save_runs_again_on_the_rebuilt_space(
    tmp_path, runtime, monkeypatch, kind,
) -> None:
    origin = runtime(tmp_path / "origin", node="node-origin").facade
    space = origin.create_space("projection").space_id
    origin.write_text(space, "a.md", "old")
    shutil.copytree(tmp_path / "origin", tmp_path / "home")
    facade = runtime(tmp_path / "home", node="node-peer").facade
    source, target = origin.sync_host(space), facade.sync_host(space)
    if kind == "mkdir":
        origin.mkdir(space, "dir")
    else:
        origin.remove(space, "a.md", permanent=True)
    cursor = facade.change_cursor(space)
    update, vector = source.read_update("tree", target.read_vectors(("tree",))["tree"])
    owner = next(kind for kind in type(facade).__mro__ if "_project_remote" in vars(kind))
    real, calls = owner._project_remote, []

    def once(self, *args):
        real(self, *args)
        calls.append(len(self._effect_context.pending))
        if len(calls) == 1:
            raise OSError("injected after the projection")

    monkeypatch.setattr(owner, "_project_remote", once)
    assert isinstance(target.apply_remote("tree", update, vector, "node-origin"), Accepted)
    assert len(calls) == 2 and calls[0] > 0
    assert _rows(facade, space, cursor) == [("created", "dir") if kind == "mkdir" else ("removed", "a.md")]


def test_a_file_born_by_an_unknown_tree_update_is_created_once_its_content_is_here(
    tmp_path, runtime, monkeypatch,
) -> None:
    origin = runtime(tmp_path / "origin", node="node-origin").facade
    space = origin.create_space("birth").space_id
    shutil.copytree(tmp_path / "origin", tmp_path / "home")
    facade = runtime(tmp_path / "home", node="node-peer").facade
    source, target = origin.sync_host(space), facade.sync_host(space)
    origin.write_text(space, "new.md", "new\n")
    cursor = facade.change_cursor(space)
    steps, fired = ("delta.fsync", "delta.rollback-truncate"), []

    def fail(_ops, current):
        if current in steps and current not in fired:
            fired.append(current)
            raise OSError(f"injected at {current}")

    monkeypatch.setattr(FileOps, "before", fail)

    def pull(doc_id):
        update, vector = source.read_update(doc_id, target.read_vectors((doc_id,))[doc_id])
        return target.apply_remote(doc_id, update, vector, "node-origin")

    pull("tree")
    assert tuple(fired) == steps
    pull("tree")
    assert _rows(facade, space, cursor) == []
    assert isinstance(pull(origin.stat(space, "new.md").doc_id), Accepted)
    assert _rows(facade, space, cursor) == [("created", "new.md")]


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
