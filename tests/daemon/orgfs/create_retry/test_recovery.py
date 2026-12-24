"""A UUID with a durable initialization never acquires another one on retry."""

from __future__ import annotations

from multiprocessing import get_context
import os
from pathlib import Path
import shutil
from uuid import uuid4

from pycrdt import Doc, Map
import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import spaces
from mobe.core.edge.adapters.storage.replicated_spaces.membership import read_space
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import DELTA_MAGIC, encode_batch, encode_record, encode_state, scan_delta
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.core.edge.adapters.storage.replicated_spaces.state.files import FileStateStore
from mobe.error.codes import ORGFS_LAYOUT_UNSUPPORTED, SUBMIT_OUTCOME_UNKNOWN
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.batch_commit.support import open_runtime

from .support import FIRST, SECOND, fail_create_and_cleanup, space_path


def _retry(fs, sid, name, answer, error_code="already-exists"):
    if answer is None:
        with pytest.raises(OrgFsError) as failure:
            fs.create_space(name, space_id=sid)
        assert failure.value.code == error_code
    else:
        assert fs.create_space(name, space_id=sid) == answer


@pytest.mark.parametrize("name", ["first", *[pytest.param("second", id=f"second-{i + 1}") for i in range(20)]])
def test_retry_after_commit_and_cleanup_fail(tmp_path, runtime, monkeypatch, name):
    sid = str(uuid4())
    home = tmp_path / "node"
    node = runtime(home)
    path = space_path(home, sid)
    with monkeypatch.context() as fault:
        fault.setattr(spaces, "timestamp", lambda: FIRST)
        fired = fail_create_and_cleanup(fault, path)
        with pytest.raises(OrgFsError) as first:
            node.facade.create_space("first", space_id=sid)
        assert first.value.code == SUBMIT_OUTCOME_UNKNOWN
    assert fired["delta.write"] >= 2 and fired["discard.rename"] == 1
    assert node.facade.spaces() == ()
    assert (path / "batch.pending").is_file()

    monkeypatch.setattr(spaces, "timestamp", lambda: SECOND)
    original = spaces.SpaceInfo(sid, "first", node.author, FIRST)
    if name != "first":
        before = _snapshot(path)
        _retry(node.facade, sid, name, None)
        assert node.facade.spaces() == ()
        assert _snapshot(path) == before
    _retry(node.facade, sid, "first", original)
    assert node.facade.spaces() == (original,)
    assert not (path / "batch.pending").exists()
    assert (path / "meta.state").is_file()
    assert not scan_delta((path / "meta.delta").read_bytes()).records
    assert not scan_delta((path / "tree.delta").read_bytes()).records
    node.facade.mkdir(sid, "usable")
    node.close()
    reopened = runtime(home)
    assert reopened.facade.spaces() == (original,)
    assert reopened.facade.stat(sid, "usable").kind == "dir"


def _snapshot(path):
    assert path.is_dir()
    return {
        item.relative_to(path): None if item.is_dir() else item.read_bytes()
        for item in path.rglob("*")
    }


def _replace_meta_without_owner(path):
    meta = Doc()
    meta.get("space", type=Map)["name"] = "first"
    (path / "meta.delta").unlink()
    (path / "meta.state").write_bytes(encode_state(meta.get_update()))


@pytest.mark.parametrize("marker", [False, True])
@pytest.mark.parametrize("documents", ["neither", "ownerless-meta", "meta", "tree", "both"])
@pytest.mark.parametrize("name", ["first", "second"])
def test_retry_from_partial_directory(tmp_path, runtime, monkeypatch, marker, documents, name):
    sid = str(uuid4())
    first_home, retry_home = tmp_path / "first", tmp_path / "retry"
    first, retry = runtime(first_home), runtime(retry_home)
    monkeypatch.setattr(spaces, "timestamp", lambda: FIRST)
    original = first.facade.create_space("first", space_id=sid)
    first.facade.write_text(sid, "child.md", "original body")
    first.close()
    path = space_path(retry_home, sid)
    shutil.copytree(space_path(first_home, sid), path)
    if not marker:
        (path / "space.json").unlink()
    if documents in {"neither", "tree"}:
        (path / "meta.delta").unlink()
    if documents in {"neither", "ownerless-meta", "meta"}:
        (path / "tree.delta").unlink()
        shutil.rmtree(path / "docs")
        (path / "docs").mkdir()
    if documents == "ownerless-meta":
        _replace_meta_without_owner(path)
    before = _snapshot(path)
    monkeypatch.setattr(spaces, "timestamp", lambda: SECOND)

    if not marker and documents in {"tree", "both"}:
        _retry(retry.facade, sid, name, None, ORGFS_LAYOUT_UNSUPPORTED)
        assert _snapshot(path) == before
        retry.close()
        reopened = runtime(retry_home)
        _retry(reopened.facade, sid, name, None, ORGFS_LAYOUT_UNSUPPORTED)
        assert _snapshot(path) == before
        return
    if marker and documents == "tree":
        _retry(retry.facade, sid, name, None, "content-pending")
        assert _snapshot(path) == before
        retry.close()
        reopened = runtime(retry_home)
        assert reopened.facade.spaces() == ()
        _retry(reopened.facade, sid, name, None, "content-pending")
        assert _snapshot(path) == before
        return
    if marker and documents in {"meta", "both"}:
        code = "content-pending" if documents == "meta" and name == "first" else "already-exists"
        _retry(retry.facade, sid, name, original if documents == "both" and name == "first" else None, code)
        assert _snapshot(path) == before
        expected = original
    else:
        expected = spaces.SpaceInfo(sid, name, retry.author, SECOND)
        _retry(retry.facade, sid, name, expected)
        assert len(scan_delta((path / "meta.delta").read_bytes()).records) == 1
        assert len(scan_delta((path / "tree.delta").read_bytes()).records) == 1
    retry.close()
    reopened = runtime(retry_home)
    assert reopened.facade.spaces() == (expected,)
    if marker and documents == "meta":
        _retry(reopened.facade, sid, "first", None, "content-pending")


@pytest.mark.parametrize("name", ["first", "second"])
@pytest.mark.parametrize("restart", [False, True], ids=["live", "startup"])
@pytest.mark.parametrize(
    ("damage", "code"),
    [
        ("missing-meta", "content-pending"),
        ("ownerless-meta", "content-pending"),
        ("meta-update", "unavailable"),
        ("meta-framing", ORGFS_LAYOUT_UNSUPPORTED),
        ("tree-update", "unavailable"),
        ("ownerless-tree-tail", "content-pending"),
        ("ownerless-damaged-first-tree-record", "content-pending"),
    ],
)
def test_incomplete_or_unreadable_space_preserves_stored_child(tmp_path, runtime, damage, code, restart, name):
    sid = str(uuid4())
    source = runtime(tmp_path / "source")
    source.facade.create_space("first", space_id=sid)
    source.facade.write_text(sid, "child.md", "original body")
    assert source.facade.read_text(sid, "child.md")[0] == "original body"
    source.close()

    home = tmp_path / "retry"
    node = None if restart else runtime(home)
    path = space_path(home, sid)
    shutil.copytree(space_path(tmp_path / "source", sid), path)
    assert any(file.is_file() for file in (path / "docs").iterdir())
    if damage == "missing-meta":
        (path / "meta.delta").unlink()
    elif damage == "ownerless-meta":
        _replace_meta_without_owner(path)
    elif damage == "meta-update":
        (path / "meta.delta").unlink()
        (path / "meta.state").write_bytes(encode_state(b"\xff"))
    elif damage == "meta-framing":
        (path / "meta.delta").write_bytes(b"invalid delta framing")
    elif damage == "tree-update":
        delta = path / "tree.delta"
        root, child = scan_delta(delta.read_bytes()).records
        delta.write_bytes(DELTA_MAGIC + encode_record(root) + encode_record(b"\xff") + encode_record(child))
    else:
        _replace_meta_without_owner(path)
        delta = path / "tree.delta"
        if damage == "ownerless-damaged-first-tree-record":
            delta.write_bytes(delta.read_bytes()[: len(DELTA_MAGIC) + 9])
            scan = scan_delta(delta.read_bytes())
            assert scan.torn and not scan.records
        else:
            with delta.open("ab") as stream:
                stream.write(b"torn")
    before = _snapshot(path)

    if node is None:
        node = runtime(home)
        assert _snapshot(path) == before
        with pytest.raises(OrgFsError) as refused:
            node.facade.space_meta(sid)
        assert refused.value.code == code
    if damage in {"meta-update", "tree-update"}:
        with pytest.raises(OrgFsError) as refused:
            node.facade.create_space(name, space_id=sid)
        assert (refused.value.code, refused.value.details["reason"]) == (code, "undecodable-update")
    else:
        _retry(node.facade, sid, name, None, code)
    assert node.facade.spaces() == ()
    assert node.stores.snapshot_ids() == ()
    assert _snapshot(path) == before
    node.close()
    assert _snapshot(path) == before


@pytest.mark.parametrize("document", ["meta", "tree"])
def test_retry_reports_typed_error_for_undecodable_redo(tmp_path, runtime, document):
    sid = str(uuid4())
    source = runtime(tmp_path / "source")
    source.facade.create_space("first", space_id=sid)
    source.facade.write_text(sid, "child.md", "original body")
    source.close()

    home = tmp_path / "retry"
    node = runtime(home)
    path = space_path(home, sid)
    shutil.copytree(space_path(tmp_path / "source", sid), path)
    appends = tuple(
        (doc_id, scan_delta((path / f"{doc_id}.delta").read_bytes()).records[0])
        for doc_id in ("meta", "tree")
    )
    (path / "batch.pending").write_bytes(encode_batch(Batch(appends=appends)))
    (path / f"{document}.state").write_bytes(encode_state(b"\xff"))

    with pytest.raises(OrgFsError) as error:
        node.facade.create_space("first", space_id=sid)
    assert error.value.code == "unavailable"
    assert error.value.details["reason"] == "undecodable-update"
    assert node.facade.spaces() == ()


@pytest.mark.parametrize("journal", [False, True], ids=["checkpoint-only", "with-journal"])
@pytest.mark.parametrize("restart", [False, True], ids=["live", "startup"])
def test_markerless_legacy_tree_is_refused_without_writes(tmp_path, runtime, journal, restart):
    sid = str(uuid4())
    source = runtime(tmp_path / "source")
    source.facade.create_space("first", space_id=sid)
    source.facade.write_text(sid, "child.md", "original body")
    source.close()
    store = FileStateStore.open(space_path(tmp_path / "source", sid))
    tree = store.load("tree")
    store.close()
    assert tree is not None

    home = tmp_path / "retry"
    node = None if restart else runtime(home)
    path = space_path(home, sid)
    path.mkdir(parents=True)
    (path / "tree.loro").write_bytes(f"legacy-doc/1\ntree-{sid}\n".encode() + tree)
    if journal:
        (path / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
    before = _snapshot(path)

    if node is None:
        node = runtime(home)
        assert _snapshot(path) == before
    _retry(node.facade, sid, "first", None, ORGFS_LAYOUT_UNSUPPORTED)
    node.close()
    assert _snapshot(path) == before


def test_recovery_of_an_existing_space_needs_no_new_transport_room(tmp_path, runtime, monkeypatch):
    sid = str(uuid4())
    home = tmp_path / "node"
    node = runtime(home)
    with monkeypatch.context() as fault:
        fault.setattr(spaces, "timestamp", lambda: FIRST)
        fired = fail_create_and_cleanup(fault, space_path(home, sid))
        with pytest.raises(OrgFsError) as first:
            node.facade.create_space("first", space_id=sid)
        assert first.value.code == SUBMIT_OUTCOME_UNKNOWN
    assert fired["discard.rename"] == 1
    monkeypatch.setattr(node, "_registration_room", lambda: (0, 0))
    _retry(node.facade, sid, "second", None)
    original = spaces.SpaceInfo(sid, "first", node.author, FIRST)
    _retry(node.facade, sid, "first", original)
    assert not node._room_reserved


def test_retry_cannot_claim_another_owners_space(tmp_path, runtime, monkeypatch):
    sid = str(uuid4())
    first, retry = runtime(tmp_path / "first"), runtime(tmp_path / "retry", author="user:other")
    monkeypatch.setattr(spaces, "timestamp", lambda: FIRST)
    original = first.facade.create_space("first", space_id=sid)
    first.close()
    path = space_path(tmp_path / "retry", sid)
    shutil.copytree(space_path(tmp_path / "first", sid), path)
    before = (path / "meta.delta").read_bytes()
    _retry(retry.facade, sid, "first", None)
    assert retry.facade.spaces() == ()
    assert (path / "meta.delta").read_bytes() == before
    retry.close()
    assert runtime(tmp_path / "retry", author="user:other").facade.spaces() == (original,)


def _crash_create(home: Path, sid: str, phase: str) -> None:
    old_append = FileStateStore._append

    def before(_ops, step):
        if step == phase:
            os._exit(81)

    def append(store, doc_id, update):
        if phase == "before-tree" and doc_id == "tree":
            os._exit(81)
        return old_append(store, doc_id, update)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(spaces, "timestamp", lambda: FIRST)
        patch.setattr(FileOps, "before", before)
        patch.setattr(FileStateStore, "_append", append)
        open_runtime(home).facade.create_space("first", space_id=sid)


@pytest.mark.parametrize("phase", ["space.rename", "pending.rename", "before-tree", "pending.unlink"])
def test_retry_at_create_crash_points(tmp_path, runtime, monkeypatch, phase):
    sid = str(uuid4())
    crashed = tmp_path / "crashed"
    process = get_context("spawn").Process(target=_crash_create, args=(crashed, sid, phase))
    process.start()
    try:
        process.join(timeout=20)
        assert process.exitcode == 81
    finally:
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
        process.close()

    path = space_path(crashed, sid)
    saved = phase in {"before-tree", "pending.unlink"}
    assert not (path / "join.pending").exists()
    assert not (path.parent / f".join-kept-{sid}").exists()
    assert (path / "batch.pending").exists() == saved
    assert (path / "space.json").exists() == (phase != "space.rename")
    meta_delta = path / "meta.delta"
    assert meta_delta.exists() == saved
    if saved:
        meta = Doc()
        for update in scan_delta(meta_delta.read_bytes()).records:
            meta.apply_update(update)
        saved_meta = read_space(meta)
        assert saved_meta["spaceId"] == sid
        assert saved_meta["name"] == "first"
        assert saved_meta["owner"] == "user:batch"
        assert saved_meta["createdAt"] == FIRST
    assert (path / "tree.delta").exists() == (phase == "pending.unlink")
    monkeypatch.setattr(spaces, "timestamp", lambda: SECOND)
    for name in ("first", "second"):
        for restart in (False, True):
            home = tmp_path / f"{name}-{restart}"
            if restart:
                shutil.copytree(path, space_path(home, sid))
            retry = runtime(home)
            if not restart:
                shutil.copytree(path, space_path(home, sid))
            expected = spaces.SpaceInfo(sid, "first" if saved else name, retry.author, FIRST if saved else SECOND)
            if saved and name != "first":
                replica = space_path(home, sid)
                before = _snapshot(replica)
                _retry(retry.facade, sid, name, None)
                assert _snapshot(replica) == before
                assert retry.facade.spaces() == ((expected,) if restart else ())
            _retry(retry.facade, sid, expected.name, expected)
            retry.facade.mkdir(sid, "usable")
            retry.close()
            assert runtime(home).facade.spaces() == (expected,)
