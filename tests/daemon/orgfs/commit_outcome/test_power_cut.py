# Decisions (slice #1550, design gui-polls-and-write-locks §B.5.1):
# - A power cut is modelled, not performed.  A record counts as durable only
#   after a file sync of it returned, and an unlinked ``batch.pending`` stays
#   gone only after a sync of the space directory returned.
# - ``restore`` is the single-document command that answers a repeated request
#   without a commit, so a success may rest on a record nobody synced.  The
#   case holds for the first answer as well as for the repeated one.
# - ``FileOps.after`` fails a rename or unlink that did take effect.  Whether
#   the rename happened is then read from the disk; when that check fails too,
#   the rename counts as done.
"""What an answer may rest on when the machine stops right after it."""

from __future__ import annotations

import os
import shutil

import pytest
from pycrdt import Doc, Text

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN


_POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="requires POSIX permission bits")

SPACE_ID = "00000000-0000-4000-8000-000000000001"


@pytest.mark.parametrize("faults", [
    ("delta.fsync",), ("delta.fsync", "delta.rollback-truncate"),
], ids=["append", "append and rollback"])
@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt], ids=["error", "interrupt"])
def test_a_repeated_request_never_succeeds_on_an_unsynced_record(
    tmp_path, runtime, monkeypatch, faults, error,
) -> None:
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("repeat").space_id
    facade.write_text(space, "a.md", "old")
    facade.remove(space, "a.md")
    node = "id:" + facade.trash(space)[0].node_id
    fired, synced = [], []
    real = FileOps.fsync

    def before(_ops, step):
        if step in faults and step not in fired:
            fired.append(step)
            raise error(f"injected at {step}")

    def fsync(ops, fd, step):
        real(ops, fd, step)
        synced.append(step)

    monkeypatch.setattr(FileOps, "before", before)
    monkeypatch.setattr(FileOps, "fsync", fsync)
    try:
        facade.restore(space, node)
    except OrgFsError:
        facade.restore(space, node)
    assert tuple(fired) == faults
    assert {"delta.fsync", "state.fsync"} & set(synced), synced
    assert facade.read_text(space, "a.md")[0] == "old"


@pytest.mark.parametrize(("step", "check_fails"), [
    ("pending.rename", False), ("pending.rename", True), ("pending.unlink", False),
])
def test_a_step_that_took_effect_before_it_raised_is_a_saved_write(
    tmp_path, runtime, monkeypatch, step, check_fails,
) -> None:
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("effect").space_id
    facade.write_text(space, "a.md", "old")
    fired = []

    def after(_ops, current):
        if current == step and not fired:
            fired.append(step)
            raise OSError(f"injected after {step}")

    def before(_ops, current):
        if check_fails and current == "pending.check":
            raise OSError("injected in the check")

    monkeypatch.setattr(FileOps, "after", after)
    monkeypatch.setattr(FileOps, "before", before)
    facade.write_text(space, "a.md", "A")
    assert fired == [step]
    assert facade.read_text(space, "a.md")[0] == "A"
    shutil.copytree(tmp_path / "home", tmp_path / "copy")
    assert runtime(tmp_path / "copy", node="node-check").facade.read_text(space, "a.md")[0] == "A"


def _text(value: str) -> bytes:
    source = Doc()
    source.get("text", type=Text).insert(0, value)
    return source.get_update()


def _read(state: bytes | None) -> str:
    target = Doc()
    text = target.get("text", type=Text)
    if state:
        target.apply_update(state)
    return str(text)


def test_an_old_delete_does_not_return_over_a_document_written_again(tmp_path, monkeypatch) -> None:
    home, kept = tmp_path / SPACE_ID, tmp_path / "kept"
    store = FileStateStore.open(home, create=True)
    store.commit(Batch(appends=(("doc-a", _text("first")), ("tree", _text("t1")))))
    fired = []
    real = FileOps.fsync_dir

    def fsync_dir(ops, path, step):
        if step == "pending.unlink-fsync-dir" and not fired:
            fired.append(step)
            raise OSError(f"injected at {step}")
        real(ops, path, step)
        if path == home:
            kept.unlink(missing_ok=True)

    def before(_ops, step):
        if step == "pending.unlink":
            shutil.copy(home / "batch.pending", kept)

    monkeypatch.setattr(FileOps, "fsync_dir", fsync_dir)
    monkeypatch.setattr(FileOps, "before", before)
    with pytest.raises(OSError):
        store.commit(Batch(appends=(("tree", _text("t2")),), deletes=("doc-a",)))
    assert fired
    store.close()
    store = FileStateStore.open(home)
    store.commit(Batch(appends=(("doc-a", _text("again")),)))
    store.close()
    if kept.exists():
        shutil.copy(kept, home / "batch.pending")
    assert _read(FileStateStore.open(home).load("doc-a")) == "again"


def test_a_reopen_whose_directory_sync_fails_is_not_usable(tmp_path, monkeypatch) -> None:
    home = tmp_path / SPACE_ID
    FileStateStore.open(home, create=True).close()
    real = FileOps.fsync_dir

    def fsync_dir(ops, path, step):
        if path == home:
            raise OSError(f"injected at {step}")
        real(ops, path, step)

    monkeypatch.setattr(FileOps, "fsync_dir", fsync_dir)
    with pytest.raises(OSError):
        FileStateStore.open(home)


@_POSIX_ONLY
def test_a_directory_fsync_refusal_is_unknown_to_the_write_caller(tmp_path, runtime) -> None:
    assert os.geteuid() != 0
    facade = runtime(tmp_path / "home").facade
    space = facade.create_space("refused").space_id
    docs = next((tmp_path / "home").rglob("space.json")).parent / "docs"
    original_mode = docs.stat().st_mode & 0o777
    docs.chmod(0o300)
    try:
        with pytest.raises(OrgFsError) as raised:
            facade.write_text(space, "new.md", "new")
        assert raised.value.code == SUBMIT_OUTCOME_UNKNOWN
        assert raised.value.details["commitState"] == "unknown"
    finally:
        docs.chmod(original_mode)


def test_an_append_after_an_interrupted_compaction_can_be_read_back(tmp_path, monkeypatch) -> None:
    space = tmp_path / "00000000-0000-4000-8000-000000000001"
    store = FileStateStore.open(space, create=True)
    source = Doc()
    text = source.get("text", type=Text)
    for part in ("A", "B"):
        before = source.get_state()
        text.insert(len(str(text)), part)
        store.commit(Batch(appends=(("doc-a", source.get_update(before)),)))
    real = FileOps.truncate

    def cut(ops, *args):
        real(ops, *args)
        raise KeyboardInterrupt("injected after the truncate")

    with monkeypatch.context() as patch:
        patch.setattr(FileOps, "truncate", cut)
        with pytest.raises(KeyboardInterrupt):
            store.compact("doc-a")
    before = source.get_state()
    text.insert(2, "C")
    store.commit(Batch(appends=(("doc-a", source.get_update(before)),)))
    assert _read(FileStateStore.open(space).load("doc-a")) == "ABC"
