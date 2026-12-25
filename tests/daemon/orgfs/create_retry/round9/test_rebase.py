"""Refusal and commit-outcome regressions at the OrgFS recovery boundaries."""

import json
from pathlib import Path
import shutil
from uuid import uuid4

from pycrdt import Doc, Map
import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import encode_batch, encode_record, encode_state
from mobe.core.domain.cells.kinds.org.interface import has_deleted_org_document
from mobe.identity import ORG_META_DOC
from mobe.error.codes import ORG_ALREADY_DELETED, SUBMIT_OUTCOME_UNKNOWN
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.runtime_state.support import pending_reclaims, reclaim_until, snapshot


def test_create_saved_reply_failure_keeps_durable_creation(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    sid = str(uuid4())
    path = node._spaces_root / sid
    committed = []

    def fail_after_save(*_args):
        committed.append(snapshot(path))
        raise OSError("injected failure after durable create")

    with monkeypatch.context() as fault:
        fault.setattr(node.facade, "_settle_durable", fail_after_save)
        with pytest.raises(OrgFsError) as failed:
            node.facade.create_space("original", space_id=sid)
    assert (failed.value.code, failed.value.details["commitState"]) == (SUBMIT_OUTCOME_UNKNOWN, "saved")
    assert len(committed) == 1 and {"meta.delta", "tree.delta"} <= committed[0].keys()
    assert snapshot(path) == committed[0]
    assert node.facade.create_space("original", space_id=sid).space_id == sid
    original = node.facade.spaces()[0]
    node.close()
    reopened = runtime(home)
    assert reopened.facade.create_space("original", space_id=sid) == original


def test_saved_organization_creation_retries_without_restart(tmp_path, runtime, monkeypatch):
    node = runtime(tmp_path / "home")
    sid = str(uuid4())
    name = f"group-{sid}"

    def fail_after_save(*_args):
        raise OSError("injected failure after durable create")

    with monkeypatch.context() as fault:
        fault.setattr(node.facade, "_settle_durable", fail_after_save)
        with pytest.raises(OrgFsError) as failed:
            node.facade.create_space(name, space_id=sid)
    assert (failed.value.code, failed.value.details["commitState"]) == (SUBMIT_OUTCOME_UNKNOWN, "saved")
    assert sid not in node.facade._registries
    created = node.facade.create_space(name, space_id=sid)
    assert created.space_id == sid and created.name == name
    assert node.facade.spaces() == (created,)


@pytest.mark.parametrize("conflict", ["name", "owner", "deleted-org", "deleted-org-redo"])
def test_refused_create_does_not_open_or_repair_stored_space(tmp_path, runtime, monkeypatch, conflict):
    origin = runtime(tmp_path / "origin", author="user:other" if conflict == "owner" else "user:batch")
    sid = str(uuid4())
    deleted = conflict.startswith("deleted-org")
    name = f"group-{sid}" if deleted else "original"
    original = origin.facade.create_space(name, space_id=sid)
    redo = None
    if deleted:
        origin.facade.mkdir(sid, "directory")
        state = "active" if conflict == "deleted-org-redo" else "deleted"
        origin.facade.write_text(sid, ORG_META_DOC, json.dumps({"state": state}))
        if conflict == "deleted-org-redo":
            item = origin.facade._one(origin.facade._space(sid), ORG_META_DOC)
            doc = _ContentDocument(update=origin.stores.get(sid).load(item.doc_id))
            frontier = doc.doc.get_state()
            doc.set(json.dumps({"state": "deleted"}), atomic_json=doc.is_atomic_json)
            redo = encode_batch(Batch(appends=((item.doc_id, doc.doc.get_update(frontier)),)))
    origin.close()
    node = runtime(tmp_path / "destination")
    monkeypatch.setattr(node, "_deleted_org_document", has_deleted_org_document)
    path = node._spaces_root / sid
    shutil.copytree(origin._spaces_root / sid, path)
    if conflict == "name":
        (path / "docs").rmdir()
    with (path / "meta.delta").open("ab") as tail:
        tail.write(b"torn")
    (path / "batch.pending.tmp").write_bytes(b"interrupted")
    if redo is not None:
        (path / "batch.pending").write_bytes(redo)
    retired = path.with_name(f".discard-{sid}")
    retired.mkdir()
    (retired / "old").write_bytes(b"earlier retirement")
    node.facade.refuse_space(sid, "unavailable", {"spaceId": sid, "reason": "space-discard-incomplete"})
    replica_root = node.state_dir / "orgfs" / "replica"
    if replica_root.exists():
        replica_root.rmdir()
    refuse_before = node.facade._refused_spaces.copy()
    before = snapshot(path.parent)
    ready = []
    monkeypatch.setattr(node.facade, "_on_space_ready", lambda: ready.append(sid))

    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space("different" if conflict == "name" else name, space_id=sid)

    assert refused.value.code == (ORG_ALREADY_DELETED if deleted else "already-exists")
    assert snapshot(path.parent) == before
    assert not replica_root.exists()
    assert sid not in node.facade._spaces and sid not in node.facade._registries
    assert node.facade._refused_spaces == refuse_before
    assert ready == []
    if conflict == "name":
        assert node.facade.create_space(name, space_id=sid) == original
        assert not node.facade.has_refused_space(sid) and not retired.exists()
        assert not (path / "meta.delta").read_bytes().endswith(b"torn")
        assert ready == [sid]


def test_discard_refusal_waits_for_the_coexisting_replica_to_load(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("active").space_id
    path = node._spaces_root / sid
    retired = path.with_name(f".discard-{sid}")
    retired.mkdir()
    (retired / "old").write_bytes(b"retired copy")
    node.facade.refuse_space(sid, "unavailable", {"spaceId": sid, "reason": "space-discard-incomplete"})
    node._failed_discards.add(sid)
    before = snapshot(path)
    node._retry_space_discard(sid)
    assert not retired.exists()
    assert node.facade.has_refused_space(sid)
    assert snapshot(path) == before
    node.close()
    assert runtime(home).facade.space_meta(sid)["owner"] == node.author


def test_orphan_marker_cannot_clear_refusal_for_lost_metadata(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("damaged").space_id
    node.facade.write_text(sid, "local.md", "keep me")
    path = node._spaces_root / sid
    node.close()
    (path / "meta.delta").unlink()
    node = runtime(home)
    assert node.facade.has_refused_space(sid)
    moved = tmp_path / "repair"
    path.rename(moved)
    marker = node._kept_join_marker(sid)
    marker.write_text("{}")
    assert node._clear_orphan_kept_marker(sid)
    assert not marker.exists()
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.details["reason"] == "owner-metadata-missing"
    assert "restart" in refused.value.message
    assert any((moved / "docs").iterdir())


def test_reclaim_waits_for_discard_but_can_proceed_with_kept_marker(tmp_path, runtime):
    node = runtime(tmp_path / "home")
    target = node.facade.create_space("target").space_id
    retained = node.facade.create_space("survivor").space_id
    digest = node.facade.write_bytes(target, "unused.bin", b"unused bytes").blob_hash
    path = node._spaces_root / retained
    retired = path.with_name(f".discard-{retained}")
    retired.mkdir()
    (retired / "old").write_bytes(b"retired copy")
    node._kept_join_marker(retained).write_text("{}")
    assert node.purge_space(target)["purged"]
    reasons = []
    reclaim_until(node, lambda: "discard-in-progress" in reasons, reasons=reasons)
    assert node.blobs.contains(digest)
    assert pending_reclaims(node.blobs) == (digest,)
    shutil.rmtree(retired)
    reclaim_until(node, lambda: not node.blobs.contains(digest))
    assert node._kept_join_marker(retained).is_file()
    assert pending_reclaims(node.blobs) == ()


def test_recovery_validation_does_not_repair_tail_before_refusing_bad_redo(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("bad redo").space_id
    path = node._spaces_root / sid
    node.close()
    delta = path / "meta.delta"
    delta.write_bytes(delta.read_bytes() + b"torn")
    tree = path / "tree.delta"
    tree.write_bytes(tree.read_bytes() + encode_record(b"\xff"))
    (path / "batch.pending.tmp").write_bytes(b"interrupted")
    before = snapshot(path)
    node = runtime(home)
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.details["reason"] == "undecodable-update"
    assert snapshot(path) == before


def test_bad_tree_does_not_truncate_torn_meta_on_startup(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("damaged").space_id
    path = node._spaces_root / sid
    node.close()
    delta = path / "meta.delta"
    delta.write_bytes(delta.read_bytes() + b"torn")
    tree = path / "tree.delta"
    tree.write_bytes(tree.read_bytes() + encode_record(b"\xff"))
    before = snapshot(path)

    node = runtime(home)
    with pytest.raises(OrgFsError) as refused:
        node.facade.space_meta(sid)
    assert refused.value.details["reason"] == "undecodable-update"
    assert not (path / "batch.pending.tmp").exists()
    assert snapshot(path) == before


@pytest.mark.parametrize("state", ["kept", "refused", "half-joined"])
def test_purge_preserves_shared_bytes_until_other_replica_settles(tmp_path, runtime, state):
    source = runtime(tmp_path / "source")
    other = source.facade.create_space("other").space_id
    payload = b"shared bytes"
    shared = source.facade.write_bytes(other, "shared.bin", payload).blob_hash
    source.close()

    home = tmp_path / "local"
    node = runtime(home)
    target = node.facade.create_space("target").space_id
    assert node.facade.write_bytes(target, "shared.bin", payload).blob_hash == shared
    unused = node.facade.write_bytes(target, "unused.bin", b"unused bytes").blob_hash
    path = node._spaces_root / other
    shutil.copytree(source._spaces_root / other, path)
    marker = node._kept_join_marker(other)
    marker.write_text("{}")
    if state == "refused":
        (path / "admission.json").write_bytes(b"{")
        node.close()
        node = runtime(home)
        assert node.facade.has_refused_space(other)
        away = tmp_path / "repair"
        path.rename(away)
    elif state == "half-joined":
        node.facade.begin_join(other, open_kept_store=node._open_kept_join_store)
        assert not node.facade.has_refused_space(other)
    assert {info.space_id for info in node.facade.spaces()} == {target}
    assert node.purge_space(target)["purged"]
    node._retry_blob_reclaims()
    assert node.blobs.references(digest=shared) == ()
    assert set(node.blobs.reclaim_candidates()) == {shared, unused}
    assert node.blobs.contains(shared) and node.blobs.contains(unused)

    if state == "refused":
        (away / "admission.json").unlink()
        away.rename(path)
    if state == "half-joined":
        node.facade.complete_join(other, confirm=lambda: node._remove_kept_join_marker(other))
    else:
        node.close()
        node = runtime(home)
    assert not node.facade.has_refused_space(other)
    assert node.facade.read_bytes(other, "shared.bin") == payload
    reclaim_until(node, lambda: node.blobs.pending_reclaim_count() == 0)
    assert not node.blobs.contains(unused) and node.blobs.contains(shared)
    node.facade.remove(other, "shared.bin", permanent=True)
    node.blobs.queue_reclaims(None, (shared,))
    reclaim_until(node, lambda: not node.blobs.contains(shared))


def test_known_damage_blocks_discard_of_an_ownerless_repair(tmp_path, runtime):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("original").space_id
    path = node._spaces_root / sid
    node.close()
    admission = path / "admission.json"
    admission.write_bytes(b"{")
    node = runtime(home)
    assert node.facade.has_refused_space(sid)
    admission.unlink()
    for name in ("meta.delta", "tree.delta"):
        (path / name).unlink()
    doc = Doc()
    doc.get("space", type=Map)["name"] = "operator repair in progress"
    (path / "meta.state").write_bytes(encode_state(doc.get_update()))
    before = snapshot(path)
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space("retry", space_id=sid)
    assert refused.value.details["reason"] == "invalid-admission-record"
    assert snapshot(path) == before


def test_failed_retirement_cannot_let_create_discard_an_ownerless_repair(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    sid = node.facade.create_space("original").space_id
    path = node._spaces_root / sid
    retired = path.with_name(f".discard-{sid}")
    node.close()
    retired.mkdir()
    (retired / "old").write_bytes(b"retired copy")
    for name in ("meta.state", "meta.delta", "tree.state", "tree.delta"):
        (path / name).unlink(missing_ok=True)
    doc = Doc()
    doc.get("space", type=Map)["name"] = "operator repair in progress"
    (path / "meta.state").write_bytes(encode_state(doc.get_update()))
    before = snapshot(path)
    remove = shutil.rmtree

    def block_retirement(target, *args, **kwargs):
        if target == retired:
            raise PermissionError("injected failed retirement")
        return remove(target, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(shutil, "rmtree", block_retirement)
        node = runtime(home)
    assert node.facade.has_refused_space(sid)
    assert retired.exists()
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space("retry", space_id=sid)
    assert refused.value.details["reason"] == "space-discard-incomplete"
    assert not retired.exists()
    assert snapshot(path) == before


def test_unreadable_docs_only_replica_does_not_block_startup(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    healthy = node.facade.create_space("healthy")
    sid = node.facade.create_space("ownerless").space_id
    node.facade.write_text(sid, "only.md", "only copy")
    path = node._spaces_root / sid
    node.close()
    for file in path.iterdir():
        if file.is_file():
            file.unlink()
    before = snapshot(path)
    iterdir = Path.iterdir

    def deny_docs(directory):
        if directory == path / "docs":
            raise PermissionError("injected inaccessible content directory")
        return iterdir(directory)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "iterdir", deny_docs)
        node = runtime(home)
    assert node.facade.spaces() == (healthy,)
    assert node.facade.has_refused_space(sid)
    assert snapshot(path) == before


@pytest.mark.parametrize("kept", [False, True])
def test_direct_load_refuses_a_fresh_join_marker(tmp_path, runtime, kept):
    source = runtime(tmp_path / "source")
    sid = source.facade.create_space("staged").space_id
    source.close()
    node = runtime(tmp_path / "destination")
    path = node._spaces_root / sid
    shutil.copytree(source._spaces_root / sid, path)
    (path / "join.pending").write_text("{}")
    if kept:
        node._kept_join_marker(sid).write_text("{}")
    before = snapshot(path)
    with pytest.raises(OrgFsError) as refused:
        node.facade.load_space(sid)
    assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "join-incomplete")
    assert node.facade.spaces() == () and node.stores.snapshot_ids() == ()
    assert snapshot(path) == before
