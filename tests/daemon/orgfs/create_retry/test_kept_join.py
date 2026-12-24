"""Joining over preserved local data keeps the tree and its document bodies."""

import errno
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
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import UNFINISHED_JOIN_GUIDE, join_has_local_writes
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore, has_document_payload
from mobe.core.edge.adapters.storage.replicated_spaces.membership import document_authors, row_author
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import parse_tree_row
from mobe.core.edge.adapters.storage.replicated_spaces.sync.space import StateSpaceSync
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import (
    DELTA_MAGIC,
    encode_batch,
    encode_record,
    encode_state,
    scan_delta,
)
from tests.daemon.orgfs.known_spaces.support import seed_inventory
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
        assert a.runtime._mesh(sid) is not None  # noqa: SLF001 - the owner serves the space before the join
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
    if point == "after-marker":
        complete = b.fs.complete_join

        def stop_after_marker(space_id, *, confirm):
            def stop():
                confirm()
                os._exit(82)
            return complete(space_id, confirm=stop)
        b.fs.complete_join = stop_after_marker
    if point == "after-listing":
        complete = b.fs.complete_join

        def stop_after_listing(space_id, *, confirm):
            complete(space_id, confirm=confirm)
            os._exit(82)
        b.fs.complete_join = stop_after_listing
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


def _sync_never_synced(a, b, sid):
    a.sync(sid).sync_from(b.node_id)
    assert a.fs.read_text(sid, "never-synced.md")[0] == "only copy"


@pytest.mark.parametrize("point", ["after-marker", "after-listing"])
def test_killed_join_after_marker_removal_preserves_local_copy(tmp_path, joined, point):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "never-synced.md", "only copy")
    path = lose_meta(b, sid)
    exit_at_join_point(tmp_path, sid, point)
    b.open()
    assert b.fs.read_text(sid, "never-synced.md")[0] == "only copy"
    assert not (path / "join.pending").exists()
    b.fs.join(sid)
    a.open()
    eventually(lambda: _sync_never_synced(a, b, sid))


def _expect_process_kill(target, args):
    worker = get_context("spawn").Process(target=target, args=args)
    worker.start()
    try:
        worker.join(20)
        assert worker.exitcode == 82
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(5)
        worker.close()


def _kill_with_only_join_marker(home, sid):
    path = space_path(home, sid)
    path.mkdir(parents=True)
    (path / "join.pending").write_text("{}")
    os._exit(82)


def test_process_kill_with_only_first_join_marker_is_discarded(tmp_path):
    peers = Peers(tmp_path)
    try:
        member = peers.add("node-b", "user:b")
        sid = str(uuid4())
        member.close()
        path = space_path(member.state_dir, sid)
        _expect_process_kill(_kill_with_only_join_marker, (member.state_dir, sid))
        assert (path / "join.pending").is_file()
        assert not (path / "space.json").exists()
        assert not (path / "docs").exists()
        member.open()
        assert not path.exists()
        assert member.fs.spaces() == ()
    finally:
        peers.close()


def _kill_after_first_join_pull(root, sid, remove_member=False):
    sync_from = StateSpaceSync.sync_from
    peers = Peers(root)
    owner = peers.add("node-a", "user:a")

    def stop_after_remote_catalog(self, *args, **kwargs):
        sync_from(self, *args, **kwargs)
        if remove_member:
            owner.fs.remove_member(sid, "user:b")
            sync_from(self, *args, **kwargs)
        path = space_path(root / "node-b", sid)
        assert (path / "join.pending").is_file()
        assert (path / "meta.delta").is_file() or (path / "meta.state").is_file()
        assert (path / "tree.delta").is_file() or (path / "tree.state").is_file()
        assert not has_document_payload(path)
        os._exit(82)

    StateSpaceSync.sync_from = stop_after_remote_catalog
    member = peers.add("node-b", "user:b")
    member.runtime._join_sync(sid)


def test_process_kill_mid_pull_with_only_remote_rows_is_discarded(tmp_path):
    peers = Peers(tmp_path)
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid = owner.fs.create_space("team").space_id
        owner.fs.invite(sid, member.author, "rw")
        owner.fs.write_text(sid, "remote.md", "remote only")
        member.close()
        path = space_path(member.state_dir, sid)
        _expect_process_kill(_kill_after_first_join_pull, (tmp_path, sid))
        assert (path / "join.pending").is_file()
        member.open()
        assert not path.exists()
        assert member.fs.spaces() == ()
    finally:
        peers.close()


def _refused_with_local_data(peer, sid, before, *, opens_without_marker=True, joinable=True):
    path = space_path(peer.state_dir, sid)
    assert sid not in {info.space_id for info in peer.fs.spaces()}
    with pytest.raises(OrgFsError) as refused:
        peer.fs.space_meta(sid)
    assert refused.value.code == "content-pending"
    assert refused.value.details["reason"] == "kept-join-incomplete"
    assert "local data was kept" in refused.value.message
    assert (f"mobe org fs space join {sid}" in refused.value.message) is joinable
    message = refused.value.message
    assert "join.pending" not in message
    assert "orgfs/spaces" not in message
    assert (UNFINISHED_JOIN_GUIDE in message) is opens_without_marker
    if not opens_without_marker:
        assert snapshot(path) == before
        return
    assert message.index("Join again") < message.index("last resort") < message.index(UNFINISHED_JOIN_GUIDE)
    guide = Path(__file__).parents[4] / UNFINISHED_JOIN_GUIDE
    assert "join.pending" in guide.read_text(encoding="utf-8")
    assert snapshot(path) == before


@pytest.mark.parametrize("removed", [False, True])
def test_interrupted_first_join_with_own_rows_needs_another_join(tmp_path, removed):
    peers = Peers(tmp_path)
    try:
        owner = peers.add("node-a", "user:a")
        other_device = peers.add("node-c", "user:b")
        member = peers.add("node-b", "user:b")
        sid = owner.fs.create_space("team").space_id
        owner.fs.invite(sid, member.author, "rw")
        other_device.fs.join(sid)
        other_device.fs.write_text(sid, "other-device.md", "same user")
        owner.sync(sid).sync_from(other_device.node_id)
        assert eventually(lambda: owner.fs.read_text(sid, "other-device.md")[0]) == "same user"
        other_device.close()
        owner.close()
        member.close()
        path = space_path(member.state_dir, sid)
        _expect_process_kill(_kill_after_first_join_pull, (tmp_path, sid, removed))
        assert (path / "join.pending").is_file()
        before = snapshot(path)
        member.open()
        _refused_with_local_data(member, sid, before)
        owner.open()
        if removed:
            with pytest.raises(OrgFsError) as refused:
                member.fs.join(sid)
            assert refused.value.code == "not-a-member"
            assert path.is_dir()
        else:
            member.fs.join(sid)
            assert eventually(lambda: member.fs.read_text(sid, "other-device.md")[0]) == "same user"
            assert not (path / "join.pending").exists()
            member.reopen()
            assert member.fs.read_text(sid, "other-device.md")[0] == "same user"
    finally:
        peers.close()


def test_interrupted_first_join_ignores_an_earlier_member_removal(tmp_path):
    peers = Peers(tmp_path)
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        sid = owner.fs.create_space("team").space_id
        owner.fs.invite(sid, "user:gone", "rw")
        owner.fs.remove_member(sid, "user:gone")
        owner.fs.invite(sid, member.author, "rw")
        owner.fs.write_text(sid, "remote.md", "remote only")
        owner.close()
        member.close()
        path = space_path(member.state_dir, sid)
        _expect_process_kill(_kill_after_first_join_pull, (tmp_path, sid))
        assert (path / "join.pending").is_file()
        member.open()
        assert not path.exists()
    finally:
        peers.close()


@pytest.mark.parametrize("point", ["before-fill", "before-confirmation"])
def test_killed_join_of_a_marked_replica_can_be_repeated(tmp_path, joined, point):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "never-synced.md", "only copy")
    path = space_path(b.state_dir, sid)
    b.close()
    (path / "join.pending").write_text("{}")
    exit_at_join_point(tmp_path, sid, point)
    assert (path / "join.pending").is_file()
    assert (path.parent / f".join-kept-{sid}").is_file()
    before = snapshot(path)
    b.open()
    _refused_with_local_data(b, sid, before)
    a.open()
    b.fs.join(sid)
    assert b.fs.read_text(sid, "never-synced.md")[0] == "only copy"
    assert not (path / "join.pending").exists()
    assert not (path.parent / f".join-kept-{sid}").exists()


@pytest.mark.parametrize("point", ["before-fill", "before-confirmation"])
def test_killed_rejoin_of_a_listed_space_without_own_writes_can_be_repeated(tmp_path, point):
    """A former member's space is still on the list of local spaces: its copy stays, hidden, until a join is complete."""
    peers = Peers(tmp_path)
    try:
        a, b = peers.add("node-a", "user:a"), peers.add("node-b", "user:b")
        sid = a.fs.create_space("team").space_id
        a.fs.invite(sid, b.author, "rw")
        a.fs.write_text(sid, "from-a.md", "A")
        a.fs.write_text(sid, "remote.md", "remote only")
        assert a.runtime._mesh(sid) is not None  # noqa: SLF001 - the owner serves the space before the join
        b.fs.join(sid)
        assert eventually(lambda: b.fs.read_text(sid, "remote.md")[0]) == "remote only"
        a.close()
        b.close()
        path = space_path(b.state_dir, sid)
        (path / "join.pending").write_text("{}")
        seed_inventory(b.state_dir, sid, replace=True)
        assert not join_has_local_writes(path, b.author)
        exit_at_join_point(tmp_path, sid, point)
        assert (path / "join.pending").is_file()
        before = snapshot(path)
        b.open()
        assert snapshot(path) == before
        assert sid not in {info.space_id for info in b.fs.spaces()}
        for read in (lambda: b.fs.space_meta(sid), lambda: b.fs.read_text(sid, "remote.md")):
            with pytest.raises(OrgFsError) as refused:
                read()
            assert (refused.value.code, refused.value.details["reason"]) == ("content-pending", "kept-join-incomplete")
        a.open()
        b.fs.join(sid)
        assert eventually(lambda: b.fs.read_text(sid, "remote.md")[0]) == "remote only"
        assert not (path / "join.pending").exists()
        b.reopen()
        assert b.fs.read_text(sid, "remote.md")[0] == "remote only"
    finally:
        peers.close()


def test_failed_marker_write_leaves_a_marked_replica_for_the_next_join(joined, monkeypatch):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "never-synced.md", "only copy")
    path = space_path(b.state_dir, sid)
    b.close()
    (path / "join.pending").write_text("{}")
    b.open()
    a.open()
    write = OrgFsRuntime._write_join_marker

    def full(self, space_id, *, preserve=False):
        assert preserve
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as fault:
        fault.setattr(OrgFsRuntime, "_write_join_marker", full)
        with pytest.raises(OrgFsError) as refused:
            b.fs.join(sid)
        assert "nothing was joined" in refused.value.message
    assert OrgFsRuntime._write_join_marker is write
    assert (path / "join.pending").is_file()
    b.fs.join(sid)
    assert b.fs.read_text(sid, "never-synced.md")[0] == "only copy"
    b.reopen()
    assert b.fs.read_text(sid, "never-synced.md")[0] == "only copy"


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


@pytest.mark.parametrize("kind", ["file", "edit", "edit-below-remote-row", "detail", "unreadable-tree"])
def test_old_join_marker_preserves_local_writes(tmp_path, joined, monkeypatch, kind):
    a, b, sid = joined
    writer, other = (a, b) if kind == "detail" else (b, a)
    path = space_path(writer.state_dir, sid)
    name, content = ("from-a.md", "local edit") if kind.startswith("edit") else ("only-here.md", "only copy")
    if kind == "edit-below-remote-row":
        written = writer.fs.write_text(sid, name, content)
        doc_id = writer.fs._space(sid).nodes[written.node_id].doc_id
        other.sync(sid).sync_from(writer.node_id)
        assert eventually(lambda: other.fs.read_text(sid, name)[0]) == content
        for path_name in ("from-a.md", "local.md"):
            other.fs.move(sid, path_name, f"renamed-{path_name}")
        name = "renamed-from-a.md"
        writer.sync(sid).sync_from(other.node_id)
        assert eventually(lambda: writer.fs.read_text(sid, name)[0]) == content
        rows = [parse_tree_row(wire) for wire in writer.fs._space(sid).tree.nodes.values()]
        assert writer.author not in {row_author(row) for row in rows}
        document = Doc()
        document.apply_update(writer.fs._registry(sid).store.load(doc_id))
        assert writer.author in document_authors(document)
    other.close()
    if kind == "detail":
        writer.fs.update_space_meta(sid, {"displayName": "local detail"})
    elif kind != "edit-below-remote-row":
        writer.fs.write_text(sid, name, content)
    writer.close()
    (path / "join.pending").write_text("{}")
    before = snapshot(path)
    read = Path.read_bytes

    def unreadable(file):
        if kind == "unreadable-tree" and file == path / "tree.delta":
            raise PermissionError("injected unreadable tree")
        return read(file)

    with monkeypatch.context() as fault:
        fault.setattr(Path, "read_bytes", unreadable)
        writer.open()
    _refused_with_local_data(writer, sid, before, opens_without_marker=kind != "unreadable-tree")
    with pytest.raises(OrgFsError) as offline:
        writer.fs.join(sid)
    assert offline.value.code == "no-holder-online"
    assert snapshot(path) == before
    other.open()
    writer.fs.join(sid)
    assert not (path / "join.pending").exists()
    writer.reopen()

    def synced():
        other.sync(sid).sync_from(writer.node_id)
        for peer in (writer, other):
            if kind == "detail":
                assert peer.fs.space_meta(sid)["displayName"] == "local detail"
            else:
                assert peer.fs.read_text(sid, name)[0] == content
    eventually(synced)


def test_old_join_marker_without_local_writes_is_still_removed(tmp_path):
    """The space is taken off the list because it stands for one whose join never was complete."""
    peers = Peers(tmp_path)
    try:
        a, b = peers.add("node-a", "user:a"), peers.add("node-b", "user:b")
        sid = a.fs.create_space("team").space_id
        a.fs.invite(sid, b.author, "rw")
        a.fs.write_text(sid, "remote.md", "remote only")
        b.fs.join(sid)
        b.close()
        path = space_path(b.state_dir, sid)
        (path / "join.pending").write_text("{}")
        seed_inventory(b.state_dir, replace=True)
        b.open()
        assert not path.exists()
        assert sid not in {info.space_id for info in b.fs.spaces()}
    finally:
        peers.close()


@pytest.mark.parametrize("name", ["batch.pending", "batch.pending.tmp"])
def test_old_join_marker_keeps_the_only_local_write_in_a_batch(tmp_path, name):
    peers = Peers(tmp_path)
    try:
        a, b = peers.add("node-a", "user:a"), peers.add("node-b", "user:b")
        sid = a.fs.create_space("team").space_id
        a.fs.invite(sid, b.author, "rw")
        b.fs.join(sid)
        b.close()
        a.close()
        path = space_path(b.state_dir, sid)
        clean = tmp_path / "clean"
        shutil.copytree(path, clean)
        b.open()
        written = b.fs.write_text(sid, "only-here.md", "only copy")
        doc_id = b.fs._space(sid).nodes[written.node_id].doc_id
        store = b.fs._registry(sid).store
        batch = encode_batch(Batch(appends=(("tree", store.load("tree")), (doc_id, store.load(doc_id)))))
        b.close()
        shutil.rmtree(path)
        shutil.copytree(clean, path)
        (path / name).write_bytes(batch)
        (path / "join.pending").write_text("{}")
        before = snapshot(path)
        b.open()
        _refused_with_local_data(b, sid, before)
        a.open()
        b.fs.join(sid)
        if name == "batch.pending":
            assert b.fs.read_text(sid, "only-here.md")[0] == "only copy"
    finally:
        peers.close()


def test_marked_replica_opens_without_other_members_after_the_marker_is_deleted(joined):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "only-here.md", "only copy")
    path = space_path(b.state_dir, sid)
    b.close()
    (path / "join.pending").write_text("{}")
    before = snapshot(path)
    b.open()
    _refused_with_local_data(b, sid, before)
    b.close()
    (path / "join.pending").unlink()
    b.open()
    assert b.fs.read_text(sid, "only-here.md")[0] == "only copy"
    a.open()

    def synced():
        a.sync(sid).sync_from(b.node_id)
        assert a.fs.read_text(sid, "only-here.md")[0] == "only copy"
    eventually(synced)


@pytest.mark.parametrize("lost", ["tree-missing", "tree-older", "space-file", "catalog", "owner", "admission", "tree-corrupt"])
def test_marked_replica_with_a_damaged_catalog_is_kept_without_the_last_resort(joined, tmp_path, lost):
    a, b, sid = joined
    path = space_path(b.state_dir, sid)
    b.fs.remove(sid, "local.md", permanent=True)
    b.close()
    older = tmp_path / "older"
    older.mkdir()
    for file in path.glob("tree.*"):
        shutil.copy2(file, older)
    b.open()
    b.fs.write_text(sid, "only-here.md", "only copy")
    a.close()
    b.close()
    if lost in ("tree-missing", "tree-older", "catalog"):
        for file in path.glob("tree.*"):
            file.unlink()
    if lost == "tree-older":
        for file in older.iterdir():
            shutil.copy2(file, path)
    if lost in ("space-file", "catalog"):
        (path / "space.json").unlink()
    if lost == "catalog":
        shutil.rmtree(path / "docs")
    if lost == "owner":
        for file in path.glob("meta.*"):
            file.unlink()
    if lost == "admission":
        (path / "admission.json").write_bytes(b"not a record")
    if lost == "tree-corrupt":
        (path / "tree.delta").write_bytes(b"not a tree")
    (path / "join.pending").write_text("{}")
    before = snapshot(path)
    joinable = lost in ("tree-missing", "tree-older", "owner")
    expected = {"opens_without_marker": lost == "tree-older", "joinable": joinable}
    b.open()
    _refused_with_local_data(b, sid, before, **expected)
    b.reopen()
    _refused_with_local_data(b, sid, before, **expected)
    documents = {name for name in before if name.startswith("docs/")}
    if lost == "tree-older":
        b.close()
        (path / "join.pending").unlink()
        b.open()
        assert b.fs.read_text(sid, "from-a.md")[0] == "A"
    elif expected["joinable"]:
        a.open()
        b.fs.join(sid)
        assert eventually(lambda: b.fs.read_text(sid, "from-a.md")[0]) == "A"
        assert not (path / "join.pending").exists()
    else:
        a.open()
        with pytest.raises(OrgFsError):
            b.fs.join(sid)
        assert snapshot(path) == before
    assert documents <= set(snapshot(path))
