"""Kept joins preserve the local replica until confirmation."""

from concurrent.futures import ThreadPoolExecutor
import shutil
from threading import Event

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Pending
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore, StateStoreBroken
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import scan_delta
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime
from tests.daemon.orgfs.create_retry.test_kept_join import joined as joined, lose_meta
from tests.daemon.orgfs.known_spaces.support import seed_inventory
from tests.daemon.orgfs.runtime_state.support import eventually, reclaim_until, snapshot


@pytest.mark.parametrize("phase", ["before-meta", "before-confirmation"])
def test_local_writer_during_kept_join(joined, monkeypatch, phase):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "only.md", "only copy")
    path = lose_meta(b, sid)
    with (path / "tree.delta").open("ab") as stream:
        stream.write(b"torn")
    (path.parent / f".join-kept-{sid}").write_text("{}")
    before = snapshot(path)
    a.open()
    b.open()
    paused, release = Event(), Event()
    complete = b.fs.complete_join
    fill = b.runtime._fill_joined_space

    def pause_before_fill(space_id, holders):
        assert space_id == sid
        assert b.author not in b.fs._space(sid).members
        paused.set()
        assert release.wait(15)
        return fill(space_id, holders)

    def pause_before_confirmation(space_id, *, confirm):
        assert space_id == sid
        assert b.fs._space(sid).members[b.author].mode == "rw"
        paused.set()
        assert release.wait(15)
        return complete(space_id, confirm=confirm)

    if phase == "before-meta":
        monkeypatch.setattr(b.runtime, "_fill_joined_space", pause_before_fill)
    else:
        monkeypatch.setattr(b.fs, "complete_join", pause_before_confirmation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        joining = pool.submit(b.fs.join, sid)
        try:
            assert paused.wait(10)
            writer = pool.submit(b.fs.write_text, sid, "only.md", "must not be saved")
            with pytest.raises(OrgFsError) as refused:
                writer.result(timeout=10)
            assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "joining")
            assert snapshot(path) == before
        finally:
            release.set()
        assert joining.result(timeout=10).space_id == sid
    assert b.fs.read_text(sid, "only.md")[0] == "only copy"
    b.fs.write_text(sid, "only.md", "after confirmation")
    b.reopen()
    assert b.fs.read_text(sid, "only.md")[0] == "after confirmation"


def test_refusal_before_command_owner_preserves_kept_copy(tmp_path, joined, runtime, monkeypatch):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "only.md", "only copy")
    path = lose_meta(b, sid)
    before = snapshot(path)
    isolated_home = tmp_path / "standalone"
    standalone = runtime(isolated_home, b.node_id, b.author)
    replica = standalone._spaces_root / sid
    replica.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(path, replica)

    def unavailable(space_id, holders):
        assert space_id == sid and holders == [a.node_id]
        assert sid not in standalone.facade._space_state_owners
        raise OrgFsError("no-holder-online")

    monkeypatch.setattr(standalone, "_holder_candidates", lambda: (a.node_id,))
    monkeypatch.setattr(standalone, "_fill_joined_space", unavailable)
    with pytest.raises(OrgFsError) as refused:
        standalone._join_sync(sid)
    assert refused.value.code == "no-holder-online"
    assert snapshot(replica) == before
    standalone.close()
    restored = runtime(isolated_home, b.node_id, b.author)
    assert restored.facade.spaces() == ()
    assert snapshot(replica) == before


def test_retry_after_failed_kept_join_cleanup_preserves_copy(joined, monkeypatch):
    a, b, sid = joined
    a.close()
    b.fs.write_text(sid, "only.md", "only copy")
    path = lose_meta(b, sid)
    before = snapshot(path)
    a.open()
    b.open()
    runtime = b.runtime

    def unavailable(space_id, holders):
        raise OrgFsError("no-holder-online")

    def fail_abandon(*args, **kwargs):
        raise OSError("injected cleanup failure")

    with monkeypatch.context() as fault:
        fault.setattr(runtime, "_fill_joined_space", unavailable)
        fault.setattr(b.fs, "abandon_join", fail_abandon)
        with pytest.raises(OrgFsError) as refused:
            b.fs.join(sid)
    assert refused.value.code == "no-holder-online"
    assert runtime._leftover_space(sid)
    assert snapshot(path) == before
    assert b.fs.join(sid).space_id == sid
    assert b.fs.read_text(sid, "only.md")[0] == "only copy"


def test_rejoined_space_clears_refusal_when_the_tree_commits(joined, monkeypatch):
    a, b, sid = joined
    other = b.fs.create_space("other").space_id
    unused = b.fs.write_bytes(other, "unused.bin", b"unused").blob_hash
    path = lose_meta(b, sid)
    for name in ("tree.state", "tree.delta"):
        (path / name).unlink(missing_ok=True)
    assert any((path / "docs").iterdir())
    runtime = b.open()
    assert b.fs.has_refused_space(sid)
    assert runtime.purge_space(other)["purged"]
    assert runtime.blobs.contains(unused)
    finish = runtime._finish_join

    def check_incomplete(space_id, info, holder):
        assert space_id == sid
        assert b.fs.has_refused_space(sid)
        assert not b.fs._has_committed_tree_root(b.fs._space(sid))
        assert runtime.blobs.contains(unused)
        return finish(space_id, info, holder)

    with monkeypatch.context() as pending:
        pending.setattr(runtime, "_finish_join", check_incomplete)
        joined_info = b.fs.join(sid)

    def read_restored_tree():
        b.sync(sid).sync_from(a.node_id)
        assert b.fs.read_text(sid, "from-a.md")[0] == "A"
        assert b.fs.read_text(sid, "local.md")[0] == "B"

    eventually(read_restored_tree)
    assert not b.fs.has_refused_space(sid)
    assert not b.fs.has_refused_space()
    assert runtime.checkout(sid, True)["enabled"] is True
    assert runtime._join_shortcut(sid) == joined_info
    assert b.fs.join(sid) == joined_info
    reclaim_until(runtime, lambda: runtime.blobs.pending_reclaim_count() == 0)
    assert not runtime.blobs.contains(unused)


def test_join_does_not_open_a_kept_replica_with_a_fresh_marker(joined, tmp_path):
    """The space is taken off the list because it stands for one whose join never was complete."""
    _a, b, sid = joined
    b.close()
    path = b.spaces_root / sid
    backup = tmp_path / "replica"
    path.rename(backup)
    seed_inventory(b.state_dir, replace=True)
    runtime = b.open()
    shutil.copytree(backup, path)
    marker = path / "join.pending"
    marker.write_text("{}")
    kept = runtime._kept_join_marker(sid)
    kept.write_text("{}")
    before = snapshot(path)
    assert not b.fs.has_refused_space(sid)

    with pytest.raises(OrgFsError) as refused:
        b.fs.join(sid)
    assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "join-incomplete")
    assert b.fs.spaces() == ()
    assert sid not in runtime.stores
    assert snapshot(path) == before
    assert marker.read_text() == kept.read_text() == "{}"


def test_holder_new_tree_and_content_arrive_after_kept_confirmation(joined, monkeypatch):
    a, b, sid = joined
    path = lose_meta(b, sid)
    a.fs.write_text(sid, "holder-new.md", "holder copy")
    b.open()
    complete = b.fs.complete_join

    def check_deferred(space_id, *, confirm):
        registry = b.fs._registry(sid)
        holder = a.fs.sync_host(sid)
        update, expected = holder.read_update("tree", registry.tree.doc.get_state())
        deferred = b.fs.sync_host(sid).apply_remote("tree", update, expected, a.node_id)
        assert isinstance(deferred, Pending)
        assert deferred.reason == "authority"
        return complete(space_id, confirm=confirm)

    monkeypatch.setattr(b.fs, "complete_join", check_deferred)
    assert b.fs.join(sid).space_id == sid

    def read_holder_copy():
        b.sync(sid).sync_from(a.node_id)
        assert b.fs.read_text(sid, "holder-new.md")[0] == "holder copy"

    eventually(read_holder_copy)
    b.close()
    a.close()
    b.open()
    assert b.fs.read_text(sid, "holder-new.md")[0] == "holder copy"
    assert path.is_dir()


@pytest.mark.parametrize("operation", ["commit", "compact", "admission"])
def test_preview_store_rejects_mutation(joined, operation):
    _, member, sid = joined
    path = lose_meta(member, sid)
    before = snapshot(path)
    store = FileStateStore.open_kept_join(path)
    try:
        operations = {
            "commit": lambda: store.commit(Batch(appends=(("tree", store.load("tree")),))),
            "compact": lambda: store.compact("tree"),
            "admission": lambda: store.replace_admission(b"replacement"),
        }
        with pytest.raises(StateStoreBroken):
            operations[operation]()
        assert snapshot(path) == before
    finally:
        store.close()


def test_preview_load_keeps_torn_content_tail(joined):
    _, member, sid = joined
    space = member.fs._space(sid)
    doc_id = next(node.doc_id for node in space.nodes.values() if node.name == "local.md")
    path = lose_meta(member, sid)
    _, delta = document_paths(path, doc_id)
    with delta.open("ab") as stream:
        stream.write(b"torn")
    before = snapshot(path)
    assert scan_delta(delta.read_bytes()).torn
    store = FileStateStore.open_kept_join(path)
    try:
        assert store.load(doc_id) is not None
        assert snapshot(path) == before
        assert not store.needs_compaction(doc_id)
        assert snapshot(path) == before
    finally:
        store.close()


def test_confirm_existing_catalog_without_a_remote_update(tmp_path, joined, runtime):
    _, member, sid = joined
    previous = member.fs.read_text(sid, "local.md")
    member.close()
    standalone = runtime(tmp_path / "standalone", member.node_id, member.author)
    source = member.spaces_root / sid
    copied = standalone._spaces_root / sid
    shutil.copytree(source, copied)
    facade = standalone.facade
    facade.refuse_space(sid, "content-pending", {"spaceId": sid, "reason": "kept-join-incomplete"})
    facade.begin_join(sid, open_kept_store=standalone._open_kept_join_store)
    assert facade.complete_join(sid).space_id == sid
    assert facade.read_text(sid, "local.md") == previous
    assert facade.detach_space(sid)
    with pytest.raises(OrgFsError) as missing:
        facade._space(sid)
    assert missing.value.code == "unknown-space"


@pytest.mark.parametrize("entry", ["batch", "mutation"])
def test_commit_keeps_preview_store_open(joined, monkeypatch, entry):
    _, member, sid = joined
    path = lose_meta(member, sid)
    (path.parent / f".join-kept-{sid}").write_text("{}")
    member.open()
    facade = member.fs
    facade.begin_join(sid, open_kept_store=member.runtime._open_kept_join_store)
    registry = facade._registry(sid)
    store = registry.store
    batch = Batch(appends=(("tree", store.load("tree")),))
    before = snapshot(path)
    calls = []
    reopen = facade._reopen

    def observe_reopen(*args):
        calls.append(args)
        return reopen(*args)

    monkeypatch.setattr(facade, "_reopen", observe_reopen)
    space = facade._space(sid)
    if entry == "batch":
        refused = facade._commit_batch(space, registry, batch)
    else:
        def mutate():
            pytest.fail("a local mutation ran against a preview")

        with pytest.raises(OrgFsError) as error:
            facade._commit_many(space, (("tree", mutate),))
        refused = error.value
    assert refused.code == "content-pending"
    assert calls == [] and registry.store is store and not registry.suspect
    assert snapshot(path) == before
