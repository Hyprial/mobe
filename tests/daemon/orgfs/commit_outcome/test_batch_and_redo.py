# Decisions (slice #1550, design gui-polls-and-write-locks §B.5.1):
# - A member that staged no commit answers from its own run.  When its batch was
#   not saved it runs once more, because its first answer may rest on a write
#   that is gone.  ``pending.rename`` stands for "not written".
# - The old ``batch.pending`` is put back by hand on a copy of the home.  Only
#   single-document writes follow it, since any later batch replaces it.
# - Commands that wait at the same time have no fixed order: a batched write may
#   run before a move that was submitted first.  Their callers overlap.
# - No command commits twice today, so the guard case makes ``mkdir`` do it.
"""Members of a failed batch, and what a redo must do to the disk."""

from __future__ import annotations

import os
from pathlib import Path
import shutil

import pytest
from pycrdt import Doc, Map

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.commit import BatchStore
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _StagedChange
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore, MemoryStateStore
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN
from tests.daemon.orgfs.batch_commit.support import Gate, Steps

SPACE_ID = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def opened(tmp_path, runtime):
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("members").space_id
    for name in ("a.md", "b.md", "gate.md"):
        facade.write_text(space, name, "old")
    return facade, space


def _count_runs(facade, content) -> list[str]:
    runs = []
    real = facade._execute_space_operation

    def execute(operation):
        if getattr(operation, "content", None) == content:
            runs.append(content)
        return real(operation)

    facade._execute_space_operation = execute
    return runs


def test_an_unchanged_write_does_not_share_the_failure_of_its_batch(opened, monkeypatch) -> None:
    facade, space = opened
    steps = Steps(monkeypatch)
    gate = Gate(facade, space)
    runs = _count_runs(facade, "old")
    steps.fail("pending.rename", skip=1)
    unchanged, changed = outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "old"),
        lambda: facade.write_text(space, "b.md", "B"),
    ])
    gate.open(outcomes)
    assert getattr(changed.error, "code", None) == "unavailable"
    assert unchanged.error is None and len(runs) == 2


def test_an_unchanged_answer_that_rests_on_a_lost_write_is_not_given(opened, monkeypatch) -> None:
    facade, space = opened
    steps = Steps(monkeypatch)
    gate = Gate(facade, space)
    steps.fail("pending.rename", skip=1)
    lost, same = outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "A"),
        lambda: facade.write_text(space, "a.md", "A"),
    ])
    gate.open(outcomes)
    assert getattr(lost.error, "code", None) == "unavailable"
    assert same.error is None and facade.read_text(space, "a.md")[0] == "A"


def test_a_refusal_that_rests_on_a_lost_write_is_not_given(opened, monkeypatch) -> None:
    facade, space = opened
    version = facade.stat(space, "a.md").version
    steps = Steps(monkeypatch)
    gate = Gate(facade, space)
    steps.fail("pending.rename", skip=1)
    lost, guarded = outcomes = gate.queue([
        lambda: facade.write_text(space, "a.md", "A"),
        lambda: facade.write_text(space, "a.md", "guarded", expect_version=version),
    ])
    gate.open(outcomes)
    assert getattr(lost.error, "code", None) == "unavailable"
    assert guarded.error is None and facade.read_text(space, "a.md")[0] == "guarded"


@pytest.mark.parametrize("stored", [False, True], ids=["text", "stored"])
def test_text_that_is_not_utf8_is_refused_without_harming_its_neighbours(opened, monkeypatch, stored) -> None:
    facade, space = opened
    write = facade.write_text_stored if stored else facade.write_text
    steps = Steps(monkeypatch)
    gate = Gate(facade, space)
    first, = one = gate.queue([lambda: write(space, "a.md", "A")])
    with pytest.raises(OrgFsError) as refused:
        write(space, "bad.md", "lone \ud800 surrogate")
    last, = two = gate.queue([lambda: write(space, "b.md", "B")])
    gate.open(one + two)
    assert refused.value.code == "invalid-argument"
    assert first.error is last.error is None
    assert [facade.read_text(space, name)[0] for name in ("a.md", "b.md")] == ["A", "B"]
    assert "bad.md" not in {node.name for node in facade.listdir(space, "")}
    assert steps.count("pending.write") == 2, "the gate's write and one batch"


def test_a_superseded_write_never_carries_the_later_text(opened) -> None:
    facade, space = opened
    gate = Gate(facade, space)
    first, second = outcomes = gate.queue([
        lambda: facade.write_text_stored(space, "a.md", "A"),
        lambda: facade.write_text_stored(space, "a.md", "B"),
    ])
    gate.open(outcomes)
    assert first.error is second.error is None
    assert first.value.version != second.value.version
    assert first.value.text is None and second.value.text == "B"


def test_a_redo_makes_a_new_document_durable_before_it_drops_the_batch(tmp_path, monkeypatch) -> None:
    source = Doc()
    source.get("map", type=Map)["key"] = 1
    update = source.get_update()
    FileStateStore.open(tmp_path / SPACE_ID, create=True).close()
    steps = Steps(monkeypatch)
    steps.fail("delta.fsync-dir")
    with pytest.raises(OSError):
        FileStateStore.open(tmp_path / SPACE_ID).commit(
            Batch(appends=(("doc-new", update), ("tree", update)))
        )
    synced = []
    real = FileOps.fsync_dir

    def fsync_dir(ops, path, step):
        synced.append((path.name, "batch.pending" in {item.name for item in (tmp_path / SPACE_ID).iterdir()}))
        return real(ops, path, step)

    monkeypatch.setattr(FileOps, "fsync_dir", fsync_dir)
    store = FileStateStore.open(tmp_path / SPACE_ID)
    assert store.recovered_batch and store.load("doc-new") is not None
    assert ("docs", True) in synced


@pytest.mark.parametrize("kind", ["write", "create", "delete"])
def test_an_old_batch_that_comes_back_changes_nothing(tmp_path, runtime, opened, monkeypatch, kind) -> None:
    facade, space = opened
    home = next((tmp_path / "home").rglob("space.json")).parent
    kept = tmp_path / "kept"
    steps = []

    def before(_ops, step):
        steps.append(step)
        if step == "pending.unlink":
            shutil.copy(home / "batch.pending", kept)

    monkeypatch.setattr(FileOps, "before", before)
    {
        "write": lambda: facade.write_text(space, "a.md", "A"),
        "create": lambda: facade.write_text(space, "new.md", "N"),
        "delete": lambda: facade.remove(space, "a.md", permanent=True),
    }[kind]()
    steps.clear()
    facade.mkdir(space, "later")
    facade.move(space, "b.md", "later/b.md")
    assert set(steps) == {"delta.write", "delta.fsync"}
    monkeypatch.setattr(FileOps, "before", lambda _ops, _step: None)
    shutil.copytree(tmp_path / "home", tmp_path / "copy")
    shutil.copy(kept, next((tmp_path / "copy").rglob("space.json")).parent / "batch.pending")
    other = runtime(tmp_path / "copy", node="node-check").facade
    assert other._registries[space].store.recovered_batch
    assert _tree(other, space) == _tree(facade, space)


def _tree(facade, space):
    nodes = [node for parent in ("", "later") for node in facade.listdir(space, parent)]
    return sorted(
        (node.path, node.version, "" if node.kind == "dir" else facade.read_text(space, node.path)[0])
        for node in nodes
    )


@pytest.mark.parametrize("second", ["disk error", "refused"])
def test_a_second_commit_that_fails_is_never_an_ordinary_failure(opened, monkeypatch, second) -> None:
    facade, space = opened
    steps = Steps(monkeypatch)
    real = type(facade)._write_tree
    calls = []

    def twice(self, target, operation, affected, changed, **options):
        real(self, target, operation, affected, changed, **options)
        calls.append("saved")

        def again():
            if second == "refused":
                raise OrgFsError("protected-path")

        if second == "disk error":
            steps.fail("delta.write")
        real(self, target, again, affected, changed)
        calls.append("saved")

    monkeypatch.setattr(type(facade), "_write_tree", twice)
    with pytest.raises(OrgFsError) as raised:
        facade.mkdir(space, "dir")
    assert calls == ["saved"]
    assert raised.value.code == SUBMIT_OUTCOME_UNKNOWN
    assert raised.value.details["commitState"] == "unknown"
    assert "dir" in {node.name for node in facade.listdir(space, "")}


@pytest.mark.parametrize("step", ["delta.write", "pending.unlink"])
def test_create_retry_distinguishes_discarded_and_saved_batches(tmp_path, runtime, monkeypatch, step) -> None:
    home = tmp_path / "home"
    node = runtime(home)
    facade = node.facade
    steps = Steps(monkeypatch)
    steps.fail(step, times=9)
    with pytest.raises(OrgFsError) as raised:
        facade.create_space("new", space_id=SPACE_ID)
    assert facade.spaces() == ()
    persisted = list(home.rglob("space.json"))
    if step == "delta.write":
        assert raised.value.code == "unavailable" and persisted == []
    else:
        assert (raised.value.code, raised.value.details["commitState"]) == (SUBMIT_OUTCOME_UNKNOWN, "saved")
        assert raised.value.details["spaceId"] == SPACE_ID
        assert len(persisted) == 1 and persisted[0].parent.name == SPACE_ID
    steps.fail(step, times=0)
    original = facade.create_space("new", space_id=SPACE_ID)
    assert facade.spaces() == (original,)
    node.close()
    assert runtime(home).facade.create_space("new", space_id=SPACE_ID) == original


@pytest.mark.parametrize("step", ["delta.write", "pending.unlink"])
def test_a_space_that_could_not_be_created_is_gone_and_can_be_asked_for_again(
    tmp_path, runtime, monkeypatch, step,
) -> None:
    home = tmp_path / "home"
    node = runtime(home)
    facade = node.facade
    steps = Steps(monkeypatch)
    steps.fail(step, times=9)
    with pytest.raises(OrgFsError) as raised:
        facade.create_space("new")
    assert raised.value.code == "unavailable" and facade.spaces() == ()
    steps.fail(step, times=0)
    assert not list(home.rglob("space.json"))
    created = facade.create_space("new")
    assert created.space_id
    assert facade.spaces() == (created,)
    node.close()
    assert runtime(home).facade.spaces() == (created,)


@pytest.mark.parametrize(("steps_failed", "code", "there"), [
    (("delta.write",), SUBMIT_OUTCOME_UNKNOWN, True), (("pending.write",), "unavailable", False),
])
def test_a_failed_creation_that_cannot_be_removed_is_unknown_unless_it_was_never_written(
    tmp_path, runtime, monkeypatch, steps_failed, code, there,
) -> None:
    facade = runtime(tmp_path / "home").facade
    steps = Steps(monkeypatch)
    for step in steps_failed:
        steps.fail(step, times=9)

    replace = os.replace
    target = tmp_path / "home" / "orgfs" / "spaces" / SPACE_ID

    def refuse(source, destination, *args, **kwargs):
        if Path(source) == target:
            raise PermissionError("injected before discard rename")
        return replace(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", refuse)
        with pytest.raises(OrgFsError) as raised:
            facade.create_space("new", space_id=SPACE_ID)
    assert raised.value.code == code
    if there:
        assert raised.value.details["commitState"] == "unknown"
    assert facade.spaces() == ()
    for step in steps_failed:
        steps.fail(step, times=0)
    shutil.copytree(tmp_path / "home", tmp_path / "copy")
    found = runtime(tmp_path / "copy", node="node-check").facade.spaces()
    assert [info.space_id for info in found] == ([SPACE_ID] if there else [])


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_a_check_that_breaks_leaves_no_file_behind(opened, monkeypatch, error) -> None:
    facade, space = opened
    before = _names(facade, space)

    def broken(*_args, **_kwargs):
        raise error("injected")

    with monkeypatch.context() as patch:
        patch.setattr(type(facade), "_check_row_write", broken)
        with pytest.raises((OrgFsError, RuntimeError, OSError)):
            facade.write_text(space, "ghost.md", "G")
    assert _names(facade, space) == before
    assert facade.write_text(space, "ghost.md", "G", create_only=True).name == "ghost.md"
    assert facade.read_text(space, "ghost.md")[0] == "G"


def _names(facade, space):
    return sorted(node.name for node in facade.listdir(space, ""))


def test_rows_staged_before_a_failure_are_not_written_twice(opened, monkeypatch) -> None:
    facade, space = opened
    facade.mkdir(space, "dir")
    facade.move(space, "a.md", "dir/a.md")
    cursor = facade.change_cursor(space)
    real, calls = facade._defer_effect, []

    def defer(effect):
        if isinstance(effect, _StagedChange):
            calls.append(effect)
        if len(calls) == 2:
            raise OSError("injected")
        real(effect)

    monkeypatch.setattr(facade, "_defer_effect", defer)
    facade.remove(space, "dir", permanent=True)
    rows = [(event.kind, event.node.name) for event in facade.changes_since(space, "*", cursor)]
    assert len(calls) == 4 and sorted(rows) == [("removed", "a.md"), ("removed", "dir")]


def test_an_answer_that_cannot_be_checked_keeps_no_ordinary_code(opened, monkeypatch) -> None:
    facade, space = opened

    def broken(*_args):
        raise OrgFsError("invalid-argument", {"message": "injected"})

    monkeypatch.setattr(type(facade), "_stored_text", broken)
    with pytest.raises(OrgFsError) as raised:
        facade.write_text_stored(space, "a.md", "A")
    assert (raised.value.code, raised.value.details["commitState"]) == (SUBMIT_OUTCOME_UNKNOWN, "saved")
    assert facade.read_text(space, "a.md")[0] == "A"


def test_a_write_may_overtake_an_overlapping_move_of_another_caller(opened) -> None:
    facade, space = opened
    gate = Gate(facade, space)
    outcomes = gate.queue([
        lambda: facade.write_text(space, "b.md", "B"),
        lambda: facade.move(space, "a.md", "z.md"),
        lambda: facade.write_text(space, "a.md", "A"),
    ])
    gate.open(outcomes)
    assert [outcome.error for outcome in outcomes] == [None, None, None]
    assert _names(facade, space) == ["b.md", "gate.md", "z.md"]
    assert facade.read_text(space, "z.md")[0] == "A"


def test_a_delete_never_enters_a_batch() -> None:
    store = MemoryStateStore(SPACE_ID)
    with pytest.raises(RuntimeError):
        BatchStore(store).commit(Batch(appends=(), deletes=("doc-a",)))
