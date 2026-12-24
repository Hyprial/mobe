"""Joining over preserved local data keeps the tree and its document bodies."""

import json
import os
from multiprocessing import get_context
from pathlib import Path
import shutil
from threading import Event
from uuid import uuid4

from pycrdt import Doc, Map
import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import (
    DELTA_MAGIC,
    encode_batch,
    encode_record,
    encode_state,
    scan_delta,
)
from tests.daemon.orgfs.runtime_state.support import Peers, eventually, snapshot, tree

from .support import space_path


@pytest.fixture
def joined(tmp_path):
    peers = Peers(tmp_path)
    try:
        a = peers.add("node-a", "user:a")
        b = peers.add("node-b", "user:b")
        sid = a.fs.create_space("team").space_id
        a.fs.invite(sid, "user:b", "rw")
        a.fs.write_text(sid, "from-a.md", "A")
        b.fs.join(sid)
        b.fs.write_text(sid, "local.md", "B")
        eventually(lambda: assert_paths(a, sid, ["from-a.md", "local.md"]))
        yield a, b, sid
    finally:
        peers.close()


def assert_paths(peer, sid, expected):
    assert sorted(path for _, path, _ in tree(peer.fs, sid)) == expected


def lose_meta(b, sid):
    b.close()
    path = space_path(b.state_dir, sid)
    for name in ("meta.delta", "meta.state"):
        (path / name).unlink(missing_ok=True)
    return path


def test_join_materializes_and_syncs_kept_tree(joined):
    a, b, sid = joined
    lose_meta(b, sid)
    b.open()
    b.fs.join(sid)
    expected = ["from-a.md", "local.md"]
    assert_paths(b, sid, expected)
    assert b.fs.read_text(sid, "from-a.md")[0] == "A"
    for _ in range(2):
        with pytest.raises(OrgFsError) as caught:
            b.fs.write_text(sid, "from-a.md", "duplicate", create_only=True)
        assert caught.value.code == "stale-write"
        a.sync(sid).sync_from(b.node_id)
        assert_paths(a, sid, expected)
        assert a.fs.read_text(sid, "from-a.md")[0] == "A"
        b.reopen()
        assert_paths(b, sid, expected)
    b.fs.write_text(sid, "new.md", "C")
    eventually(lambda: assert_paths(a, sid, [*expected, "new.md"]))


@pytest.mark.parametrize("pending", [False, True])
def test_refused_join_keeps_never_synced_document(joined, pending):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "never-synced.md", "only copy")
    path = lose_meta(b, sid)
    if pending:
        (path.parent / f".join-kept-{sid}").write_text("{}")
        meta = Doc()
        meta.get("space", type=Map)["pendingDescription"] = "saved"
        (path / "batch.pending").write_bytes(encode_batch(Batch(appends=(("meta", meta.get_update()),))))
        with (path / "tree.delta").open("ab") as stream:
            stream.write(b"torn")
    before = snapshot(path)
    a.open()
    a.fs.remove_member(sid, "user:b")
    b.open()
    with pytest.raises(OrgFsError) as refused:
        b.fs.join(sid)
    assert refused.value.code == "not-a-member"
    assert path.is_dir() and snapshot(path) == before
    b.reopen()
    assert path.is_dir() and snapshot(path) == before
    a.fs.invite(sid, "user:b", "rw")
    b.fs.join(sid)
    assert b.fs.read_text(sid, "never-synced.md")[0] == "only copy"
    if pending:
        assert not (path / "batch.pending").exists()
        b.reopen()
        assert b.fs.space_meta(sid)["pendingDescription"] == "saved"


def _kill_in_join(root, sid, point):
    def stop_before_fill(_self, _sid, _holders):
        os._exit(82)

    if point == "before-fill":
        OrgFsRuntime._fill_joined_space = stop_before_fill
    if point == "after-meta-commit":
        commit = DocRegistry.commit_kept_join_meta

        def stop_after_commit(registry):
            assert registry.kept_join_meta is not None
            commit(registry)
            os._exit(82)

        DocRegistry.commit_kept_join_meta = stop_after_commit
    peers = Peers(root)
    a = peers.add("node-a", "user:a")
    b = peers.add("node-b", "user:b")
    if point == "before-confirmation":
        a.fs.remove(sid, "from-a.md", permanent=True)

        def stop_before_confirmation(space_id, *, confirm):
            assert space_id == sid
            assert b.fs._space(sid).members[b.author].mode == "rw"
            os._exit(82)

        b.fs.complete_join = stop_before_confirmation
    b.runtime._join_sync(sid)


def exit_at_join_point(tmp_path, sid, point):
    worker = get_context("spawn").Process(target=_kill_in_join, args=(tmp_path, sid, point))
    worker.start()
    try:
        worker.join(20)
        assert worker.exitcode == 82
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(5)
        worker.close()


@pytest.mark.parametrize("point", ["before-fill", "before-confirmation"])
def test_killed_join_keeps_never_synced_document(tmp_path, joined, point):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "never-synced.md", "only copy")
    path = lose_meta(b, sid)
    before = snapshot(path)
    exit_at_join_point(tmp_path, sid, point)
    b.open()
    assert path.is_dir() and snapshot(path) == before
    assert b.fs.spaces() == ()
    with pytest.raises(OrgFsError) as refused:
        b.fs.space_meta(sid)
    assert refused.value.code == "content-pending"


def test_startup_opens_join_killed_after_membership_confirmation(tmp_path, joined):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "never-synced.md", "only copy")
    path = lose_meta(b, sid)
    exit_at_join_point(tmp_path, sid, "after-meta-commit")
    marker = path.parent / f".join-kept-{sid}"
    assert marker.is_file()
    assert (path / "meta.delta").is_file()
    b.open()
    assert b.fs.read_text(sid, "never-synced.md")[0] == "only copy"
    assert not marker.exists()


@pytest.mark.parametrize("state", [
    "restored", "redo", "incomplete", "missing-tree", "damaged", "damaged-redo", "not-member", "unreadable",
    "missing-root", "invalid-admission", "dual-marker", "linked-docs", "linked-tree",
])
def test_startup_checks_kept_replica_without_changing_refused_bytes(tmp_path, monkeypatch, state):
    peers = Peers(tmp_path)
    try:
        local = peers.add("local", "user:local")
        other = peers.add("other", "user:other")
        original = local.fs.create_space("kept")
        sid = original.space_id
        local.fs.write_text(sid, "only.md", "one copy")
        local.close()
        path = space_path(local.state_dir, sid)
        backup = tmp_path / "backup"
        shutil.copytree(path, backup)
        (path / "meta.delta").unlink()
        local.open()
        with pytest.raises(OrgFsError) as refused:
            local.fs.join(sid)
        assert refused.value.code == "no-holder-online"
        marker = path.parent / f".join-kept-{sid}"
        assert marker.is_file()
        healthy = local.fs.create_space("healthy")
        local.close()
        other.close()
        if state == "redo":
            records = scan_delta((backup / "meta.delta").read_bytes()).records
            (path / "batch.pending").write_bytes(encode_batch(Batch(appends=tuple(("meta", record) for record in records))))
        elif state != "incomplete":
            (backup / "meta.delta").rename(path / "meta.delta")
        if state == "missing-tree":
            (path / "tree.delta").unlink()
        if state == "missing-root":
            (path / "tree.state").unlink(missing_ok=True)
            (path / "tree.delta").write_bytes(DELTA_MAGIC)
        if state == "damaged":
            (path / "tree.state").write_bytes(encode_state(b"\xff"))
        if state == "damaged-redo":
            (path / "batch.pending").write_bytes(encode_batch(Batch(appends=(("tree", b"\xff"),))))
        if state == "not-member":
            fixture = Peers(tmp_path / "other-owner")
            try:
                peer = fixture.add("owner", "user:another")
                peer.fs.create_space("kept", space_id=sid)
                peer.close()
                (space_path(peer.state_dir, sid) / "meta.delta").replace(path / "meta.delta")
            finally:
                fixture.close()
        if state != "restored":
            delta = path / "tree.delta"
            with delta.open("ab") as stream:
                stream.write(b"torn")
        if state == "invalid-admission":
            (path / "admission.json").write_bytes(b"{}")
            records = scan_delta((path / "meta.delta").read_bytes()).records
            assert records
            (path / "batch.pending").write_bytes(encode_batch(Batch(appends=(("meta", records[0]),))))
        if state == "dual-marker":
            (path / "join.pending").write_text("{}")
        if state == "linked-docs":
            docs = path / "docs"
            external_docs = tmp_path / "external-docs"
            docs.rename(external_docs)
            docs.symlink_to(external_docs, target_is_directory=True)
        if state == "linked-tree":
            delta = path / "tree.delta"
            external_delta = tmp_path / "external.delta"
            delta.rename(external_delta)
            delta.symlink_to(external_delta)
        before = snapshot(path)
        read = type(path).read_bytes

        def read_checked(file):
            if state == "unreadable" and file == path / "tree.delta":
                raise PermissionError("injected unreadable tree")
            return read(file)

        with monkeypatch.context() as fault:
            fault.setattr(type(path), "read_bytes", read_checked)
            local.open()
        if state in {"restored", "redo"}:
            assert local.fs.read_text(sid, "only.md")[0] == "one copy"
            assert local.fs.create_space("kept", space_id=sid) == original
            assert not marker.exists()
            assert not (path / "batch.pending").exists()
            if state == "restored":
                assert snapshot(path) == before
        else:
            assert local.fs.spaces() == (healthy,)
            with pytest.raises(OrgFsError) as refused:
                local.fs.space_meta(sid)
            assert refused.value.code == "content-pending"
            assert marker.is_file()
            assert snapshot(path) == before
            if state == "linked-tree":
                assert external_delta.read_bytes() == before["tree.delta"]
            if state == "linked-docs":
                assert docs.is_symlink() and any(external_docs.iterdir())
    finally:
        peers.close()


def test_kept_join_and_first_tree_write_repair_torn_tails(tmp_path, joined):
    a, b, sid = joined
    a.close()
    path = lose_meta(b, sid)
    previous = Doc()
    previous.get("space", type=Map)["unconfirmed"] = True
    (path / "meta.delta").write_bytes(DELTA_MAGIC + encode_record(previous.get_update()))
    for document in ("meta", "tree"):
        delta = path / f"{document}.delta"
        with delta.open("ab") as stream:
            stream.write(b"torn")
        assert scan_delta(delta.read_bytes()).torn
    marker = path.parent / f".join-kept-{sid}"
    marker.write_text("{}")
    a.open()
    a.fs.update_space_meta(sid, {"displayName": "new metadata"})
    b.open()
    assert all(scan_delta((path / f"{doc}.delta").read_bytes()).torn for doc in ("meta", "tree"))
    b.fs.join(sid)
    assert b.fs.space_meta(sid)["displayName"] == "new metadata"
    assert scan_delta((path / "tree.delta").read_bytes()).torn
    b.fs.write_text(sid, "first-write.md", "survives")
    a.close()
    b.close()
    for document in ("meta", "tree"):
        assert not scan_delta((path / f"{document}.delta").read_bytes()).torn
    b.open()
    assert b.fs.space_meta(sid)["displayName"] == "new metadata"
    assert b.fs.read_text(sid, "first-write.md")[0] == "survives"


def test_kept_marker_preserves_purge_restrictions(tmp_path, monkeypatch):
    peers = Peers(tmp_path)
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid = owner.fs.create_space("team").space_id
        owner.fs.invite(sid, member.author, "rw")
        member.fs.join(sid)
        saved_events: dict[tuple[Path, str], Event] = {}
        commit = FileStateStore.commit

        def observe_commit(store, batch):
            commit(store, batch)
            for doc_id, _ in batch.appends:
                if doc_id not in {"meta", "tree"}:
                    saved_events.setdefault((store._dir, doc_id), Event()).set()

        monkeypatch.setattr(FileStateStore, "commit", observe_commit)

        def save_and_pull(writer, reader, name, text):
            written = writer.fs.write_text(sid, name, text)
            doc_id = writer.fs._space(sid).nodes[written.node_id].doc_id
            assert doc_id is not None
            saved = saved_events.setdefault((space_path(reader.state_dir, sid), doc_id), Event())

            def finish_content_pull():
                reader.sync(sid).sync_from(writer.node_id)
                assert saved.is_set()
                assert reader.fs.read_text(sid, name)[0] == text

            eventually(finish_content_pull)

        save_and_pull(member, owner, "local.md", "B")
        save_and_pull(owner, member, "from-a.md", "A")
        for peer, reason in ((owner, "other-members"), (member, "not-local-owner")):
            marker = peer.spaces_root / f".join-kept-{sid}"
            marker.write_text("{}")
            path = space_path(peer.state_dir, sid)
            before = snapshot(path)
            with pytest.raises(OrgFsError) as refused:
                peer.runtime.purge_space(sid)
            assert refused.value.code == "space-purge-refused"
            assert refused.value.details["reason"] == reason
            assert marker.is_file()
            assert not peer.runtime._intent_path(sid).exists()
            assert snapshot(path) == before
    finally:
        peers.close()


@pytest.mark.parametrize("interrupted", [False, True])
def test_member_departure_cleans_kept_markers(tmp_path, monkeypatch, interrupted):
    peers = Peers(tmp_path)
    try:
        owner = peers.add("owner", "user:owner")
        member = peers.add("member", "user:member")
        sid = str(uuid4())
        org = f"group-{sid}"
        owner.fs.create_space(org, space_id=sid)
        acl = owner.fs.create_space(f"{org}-acl").space_id
        owner.fs.update_space_meta(sid, {"aclSpaceId": acl})
        for space_id in (sid, acl):
            owner.fs.invite(space_id, member.author, "rw")
            owner.sync(space_id)
            member.fs.join(space_id)
        markers = [member.spaces_root / f".join-kept-{space_id}" for space_id in (sid, acl)]
        for marker in markers:
            marker.write_text("{}")
        runtime = member.runtime
        receipt = runtime._member_departure_path(sid)
        if interrupted:
            unlink = Path.unlink
            acl_intent = runtime._intent_path(acl)

            def stop_before_intent_unlink(path, *args, **kwargs):
                if path == acl_intent:
                    assert not any(marker.exists() for marker in markers)
                    raise OSError("interrupted ACL purge before intent removal")
                return unlink(path, *args, **kwargs)

            with monkeypatch.context() as fault:
                fault.setattr(Path, "unlink", stop_before_intent_unlink)
                with pytest.raises(OSError, match="interrupted ACL purge"):
                    runtime.discard_member_replicas(org, sid, acl, expected_owner=owner.author, operation_id="op")
            assert not json.loads(receipt.read_text()).get("complete")
            member.reopen()
        else:
            runtime.discard_member_replicas(org, sid, acl, expected_owner=owner.author, operation_id="op")
        assert json.loads(receipt.read_text())["complete"] is True
        assert member.fs.spaces() == ()
        assert not any(marker.exists() for marker in markers)
        assert member.fs.create_space("new-acl", space_id=acl).space_id == acl
        member.fs.write_text(acl, "fresh.md", "fresh ACL replica")
        assert member.fs.read_text(acl, "fresh.md")[0] == "fresh ACL replica"
        with pytest.raises(OrgFsError) as refused:
            member.fs.create_space(org, space_id=sid)
        assert refused.value.code == "unknown-space"
    finally:
        peers.close()
