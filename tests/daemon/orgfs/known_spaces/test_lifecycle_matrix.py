"""Lifecycle operations preserve known-space rows until an explicit retirement settles."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.error.codes import ORGFS_CONTENT_PENDING, ORGFS_LAYOUT_UNSUPPORTED
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.known_spaces.support import (
    OWNER,
    PAYLOAD,
    catalog,
    damage,
    inventory,
    seed_inventory,
    writer,
)
from tests.daemon.orgfs.lifecycle.test_shared_blob_reclamation import _join, peers as peers
from tests.daemon.orgfs.runtime_state.support import reclaim_until


def _allocate(node, operation, space_id):
    if operation == "create":
        return node.facade.create_space("catalog", space_id=space_id)
    return node.join(space_id)


@pytest.mark.parametrize("operation", ["create", "join", "abandon", "purge"])
@pytest.mark.parametrize("shape", ["intact", "empty", "marked", "marked-no-writes", "unreadable", "missing"])
@pytest.mark.parametrize("listed", [False, True], ids=["unlisted", "listed"])
@pytest.mark.parametrize("busy", [False, True], ids=["idle-ledger", "busy-ledger"])
def test_lifecycle_matrix(tmp_path, runtime, operation, shape, listed, busy):
    home = tmp_path / "home"
    initial = runtime(home)
    case = catalog(home, initial)
    assert initial.facade.write_bytes(case.sibling, "kept.bin", PAYLOAD).blob_hash == case.digest
    initial.blobs.release(case.sibling, case.digest)
    case.queue(initial)
    initial.close()
    seed_inventory(home, *([case.space_id] if listed else []), replace=True)
    damage(case.directory, shape)
    with writer(home, busy):
        node = runtime(home)
        case.assert_sibling_available(node)
    sid = case.space_id
    if not listed and shape in {"empty", "marked-no-writes"}:
        reclaim_until(node, lambda: not case.directory.exists(), attempt=lambda: node._maintain_spaces(0))

    if operation == "abandon":
        assert node.facade.abandon_join(sid) is False
        if shape in {"intact", "marked", "unreadable"} or (listed and shape != "missing"):
            assert case.directory.is_dir()
    elif operation == "purge":
        if shape in {"marked", "unreadable"}:
            with pytest.raises(OrgFsError) as refused:
                node.purge_space(sid)
            code, reason = (
                (ORGFS_CONTENT_PENDING, "kept-join-incomplete") if shape == "marked"
                else ("space-purge-refused", "local-tree-author")
            )
            assert (refused.value.code, refused.value.details["reason"]) == (code, reason)
            assert refused.value.details["spaceId"] == sid
            assert shape == "marked" or "The file space.json is missing" in refused.value.message
            assert case.directory.is_dir()
            reclaim_until(node, lambda: sid in inventory(home), attempt=lambda: node._maintain_spaces(0))
        else:
            result = node.purge_space(sid)
            assert result["purged"] is (listed or shape == "intact")
            assert not case.directory.exists()
            assert sid not in inventory(home)
    elif shape == "intact" or (
        operation == "create" and not listed and shape in {"empty", "marked-no-writes", "missing"}
    ):
        assert _allocate(node, operation, sid).space_id == sid
        if shape == "intact":
            assert node.facade.read_bytes(sid, "shared.bin") == PAYLOAD
        reclaim_until(node, lambda: sid in inventory(home), attempt=lambda: node._maintain_spaces(0))
    else:
        with pytest.raises(OrgFsError) as refused:
            _allocate(node, operation, sid)
        if listed and shape in {"empty", "missing"}:
            assert refused.value.code == "unavailable"
            assert refused.value.details.get("reason") == "space-inventory-unavailable"
            assert refused.value.details.get("spaceId") == sid
        elif operation == "create" and shape == "unreadable":
            assert refused.value.code == ORGFS_LAYOUT_UNSUPPORTED
            assert refused.value.details.get("reason") == "unknown-space-json"
            assert refused.value.details.get("spaceId") == sid
        elif operation == "create":
            assert refused.value.code == ORGFS_CONTENT_PENDING
            assert refused.value.details.get("spaceId") == sid
        if listed and shape in {"empty", "missing"}:
            assert sid not in {space.space_id for space in node.facade.spaces()}
        if shape in {"marked", "unreadable"} or (listed and shape in {"empty", "marked-no-writes"}):
            assert case.directory.is_dir()
    case.assert_sibling_available(node)
    assert node.facade.read_bytes(case.sibling, "kept.bin") == PAYLOAD


def test_create_during_join_lookup_preserves_the_created_catalog(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    seed_inventory(home)
    sid = str(uuid4())
    looking, proceed = Event(), Event()

    def holders():
        looking.set()
        assert proceed.wait(5)
        return ("node-other",)

    monkeypatch.setattr(node, "_holder_candidates", holders)
    with ThreadPoolExecutor(max_workers=1) as pool:
        joining = pool.submit(node.join, sid)
        try:
            assert looking.wait(5)
            assert node.facade.create_space("created", space_id=sid).space_id == sid
            node.facade.write_bytes(sid, "kept.bin", PAYLOAD)
        finally:
            proceed.set()
        with pytest.raises(OrgFsError) as refused:
            joining.result(timeout=5)
        assert refused.value.code == "already-exists"
    assert node.facade.read_bytes(sid, "kept.bin") == PAYLOAD
    assert not node._join_marker(sid).exists()
    reclaim_until(node, lambda: sid in inventory(home), attempt=lambda: node._maintain_spaces(0))


def test_retry_join_after_abandon_only_registers_the_complete_replica(peers):
    source = peers.add("source", "user:source")
    member = peers.add("member", OWNER)
    sid = source.fs.create_space("joined").space_id
    source.fs.write_text(sid, "original.md", "authoritative content")
    member.fs.begin_join(sid)
    assert member.fs.abandon_join(sid)
    assert member.fs._await_abandon_join(sid)
    assert member.runtime is not None
    member.runtime._maintain_spaces(0)
    seed_inventory(member.state_dir)
    assert sid not in inventory(member.state_dir)
    _join(source, member, sid)
    runtime = member.runtime
    assert runtime is not None
    reclaim_until(runtime, lambda: sid in inventory(member.state_dir), attempt=lambda: runtime._maintain_spaces(0))
    assert runtime.await_text(sid, "original.md", timeout=10)[0] == "authoritative content"


def test_purge_row_is_retired_before_the_replay_intent_is_removed(tmp_path, runtime, monkeypatch):
    home = tmp_path / "home"
    node = runtime(home)
    case = catalog(home, node)
    seed_inventory(home, case.space_id)
    intent = node._intent_path(case.space_id)
    unlink = Path.unlink
    observed = []

    def stop_after_storage(path, *args, **kwargs):
        if path == intent:
            observed.append((inventory(home), node.blobs.references(space_id=case.space_id)))
            raise OSError("injected exit before deleting the purge intent")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", stop_after_storage)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            node.purge_space(case.space_id)
    assert observed
    node.close()
    restarted = runtime(home)
    assert not intent.exists()
    assert case.space_id not in inventory(home)
    assert all(case.space_id not in ids and refs == () for ids, refs in observed)
    case.assert_sibling_available(restarted)


@pytest.mark.parametrize("shape", ["intact", "empty", "marked", "unreadable", "missing"])
@pytest.mark.parametrize("listed", [False, True], ids=["unlisted", "listed"])
@pytest.mark.parametrize("busy", [False, True], ids=["idle-ledger", "busy-ledger"])
def test_departure_matrix(peers, shape, listed, busy):
    source = peers.add("source", "user:source")
    member = peers.add("member", OWNER)
    sid = str(uuid4())
    org = f"group-{sid}"
    source.fs.create_space(org, space_id=sid)
    acl = source.fs.create_space(f"{org}-acl").space_id
    source.fs.update_space_meta(sid, {"aclSpaceId": acl})
    for space_id in (sid, acl):
        _join(source, member, space_id)
    healthy = member.fs.create_space("healthy").space_id
    member.fs.write_text(healthy, "kept.md", "unaffected")
    member.close()
    seed_inventory(member.state_dir, *([sid, acl] if listed else []), replace=True)
    directory = member.spaces_root / sid
    damage(directory, shape)
    with writer(member.state_dir, busy):
        node = member.reopen()
    if shape == "intact":
        node.discard_member_replicas(org, sid, acl, expected_owner=source.author, operation_id="leave")
        for space_id in (sid, acl):
            assert not (member.spaces_root / space_id).exists()
            assert space_id not in inventory(member.state_dir)
    else:
        with pytest.raises(OrgFsError):
            node.discard_member_replicas(org, sid, acl, expected_owner=source.author, operation_id="leave")
        assert (member.spaces_root / acl).is_dir()
        if listed:
            assert {sid, acl} <= inventory(member.state_dir)
    assert member.fs.read_text(healthy, "kept.md")[0] == "unaffected"
