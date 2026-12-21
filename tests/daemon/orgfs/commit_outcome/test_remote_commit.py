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
"""A remote update follows the same commit outcome rule as a local write."""

from __future__ import annotations

import shutil

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted, Pending
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps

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
