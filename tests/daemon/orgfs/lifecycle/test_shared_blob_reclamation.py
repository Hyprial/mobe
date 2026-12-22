from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import outcome_kind
from tests.daemon.orgfs.runtime_state.support import Peers, eventually


PAYLOAD = b"\x00shared file"
OWNER = "user:owner"


@pytest.fixture
def peers(tmp_path):
    fleet = Peers(tmp_path)
    try:
        yield fleet
    finally:
        fleet.close()


def _join(source, target, space):
    if source.author != target.author:
        source.fs.invite(space, target.author, "rw")
    source.sync(space)
    assert target.fs.join(space, timeout=6).space_id == space


@pytest.mark.parametrize("action", ["purge", "leave", "expiry", "update", "retry", "resume"])
@pytest.mark.parametrize("file_state", ["current", "late", "trash", "reopened", "pinned"])
def test_cleanup_keeps_a_catalog_file(peers, monkeypatch, action, file_state):
    local = peers.add("local", OWNER)
    owner = peers.add("source", "user:source")
    data = PAYLOAD
    if action == "leave":
        space = str(uuid4())
        org = "group-" + space
        owner.fs.create_space(org, space_id=space)
        acl = owner.fs.create_space(org + "-acl").space_id
        owner.fs.update_space_meta(space, {"aclSpaceId": acl})
        _join(owner, local, space)
        _join(owner, local, acl)
    else:
        space = local.fs.create_space("cleanup").space_id
    if action == "update":
        from mobe.core.edge.adapters.storage.replicated_spaces.sync.pull import (
            EMPTY_VECTOR,
            ORGFS_PAGE_BYTES,
            SyncRequest,
        )

        mesh = local.sync(space)
        doc = local.fs.write_text(space, "large.txt", "abcdef" * 80000).doc_id
        mesh._build_page(SyncRequest(space, uuid4().hex, local.node_id, OWNER, ((doc, EMPTY_VECTOR),), ORGFS_PAGE_BYTES))
        ((digest, expires),) = mesh._temporary_blobs.items()
        data = local.runtime.blobs.get(space, digest)
    elif action == "expiry":
        mesh = local.sync(space)
        digest = mesh._put_temporary_blob(data)
        expires = mesh._temporary_blobs[digest]
    elif file_state != "late":
        digest = local.fs.write_bytes(space, "local.bin", data).blob_hash
    other = owner.fs.create_space("shared").space_id
    node = owner.fs.write_bytes(other, "shared.bin", data)
    _join(owner, local, other)
    if file_state == "late" and action not in {"expiry", "update"}:
        assert local.fs.stat(other, "shared.bin").content_state == "pending"
        digest = local.fs.write_bytes(space, "local.bin", data).blob_hash
    assert node.blob_hash == digest
    assert local.runtime.blobs.references(other, digest) == ()
    assert local.fs.read_bytes(other, "shared.bin") == data
    if file_state == "pinned":
        assert local.runtime.fetch_blob(other, digest) == data
    elif file_state == "trash":
        local.fs.remove(other, "shared.bin")
        assert [item.blob_hash for item in local.fs.trash(other)] == [digest]
    owner.close()
    if file_state == "reopened":
        local.reopen()
        if action in {"expiry", "update"}:
            mesh = local.sync(space)
            mesh._temporary_blobs[digest] = expires
    if action == "leave":
        local.runtime.discard_member_replicas(org, space, acl, expected_owner=owner.author, operation_id="test")
        assert not (local.spaces_root / acl).exists()
    elif action in {"expiry", "update"}:
        mesh._expire_temporary_blobs(expires + 1)
    elif action in {"retry", "resume"}:
        def interrupt(*_args):
            raise OSError("simulated interruption before reclaim registration")

        with monkeypatch.context() as patch:
            patch.setattr(local.runtime, "_delete_space_storage", interrupt)
            with pytest.raises(Exception, match="space-purge-incomplete"):
                local.runtime.purge_space(space)
        if action == "resume":
            local.reopen()
        else:
            assert local.runtime.purge_space(space)["purged"]
    else:
        assert local.runtime.purge_space(space)["purged"]
    assert not local.runtime.blobs.references(space, digest)
    assert local.runtime.blobs.get(other, digest) == data
    local.reopen()
    assert local.runtime.blobs.get(other, digest) == data


@pytest.mark.parametrize("condition", ["busy", "joining", "unloaded", "refused", "suspect"])
def test_cleanup_defers_until_all_space_projections_are_readable(peers, condition):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "local.bin", PAYLOAD).blob_hash
    other = str(uuid4())
    entered, release = Event(), Event()

    def hold_space():
        with local.fs._space_lock(other):
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = None
        if condition in {"busy", "suspect"}:
            local.fs.create_space("other", space_id=other)
            if condition == "busy":
                holder = pool.submit(hold_space)
                assert entered.wait(5)
            else:
                local.fs._registry(other).suspect = True
        elif condition == "joining":
            local.fs.begin_join(other)
        else:
            directory = local.spaces_root / other
            directory.mkdir()
            (directory / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
            if condition == "refused":
                runtime = local.reopen()
                assert other in local.fs._refused_spaces
        try:
            assert runtime.purge_space(target)["purged"]
            assert not runtime.blobs.references(target, digest)
            assert runtime.blobs.contains(digest)
        finally:
            release.set()
            if holder is not None:
                holder.result(timeout=5)
    if condition == "refused":
        runtime = local.reopen()
        assert runtime.blobs.contains(digest)
    if condition == "joining":
        local.fs.abandon_join(other)
        assert local.fs._await_abandon_join(other, timeout=5)
    elif condition == "suspect":
        local.fs._registry(other).suspect = False
    elif condition in {"unloaded", "refused"}:
        (directory / "journal.sqlite3").unlink()
        directory.rmdir()
    runtime._maintain_spaces(0)
    assert not runtime.blobs.contains(digest)


def test_second_purge_releases_the_last_catalog_reference(peers):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    space = local.fs.create_space("first").space_id
    other = source.fs.create_space("last").space_id
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash
    source.fs.write_bytes(other, "shared.bin", PAYLOAD)
    _join(source, local, other)
    assert not local.runtime.blobs.references(other, digest)
    assert local.runtime.purge_space(space)["purged"]
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    assert local.runtime.purge_space(other)["purged"]
    assert not local.runtime.blobs.contains(digest)


def test_reclaim_prevents_a_catalog_commit_between_check_and_unlink(peers, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import reclaims

    local = peers.add("local", OWNER)
    source = peers.add("source", "user:source")
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "data.bin", PAYLOAD).blob_hash
    other = source.fs.create_space("other").space_id
    _join(source, local, other)
    peers.disconnect(source)
    monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 1)
    source.fs.write_bytes(other, "new.bin", PAYLOAD)
    update = source.fs._registry(other).tree.get_update()
    receiver = local.fs.sync_host(other)
    entered, attempted = Event(), Event()
    took_lock = []
    store = local.runtime.blobs._store
    path = store._path(digest)
    original = Path.unlink

    def pause_unlink(item, *args, **kwargs):
        if item == path:
            entered.set()
            assert attempted.wait(5)
        return original(item, *args, **kwargs)

    def sync_catalog():
        assert entered.wait(5)
        try:
            lock = other_lock
            acquired = lock.acquire(blocking=False)
            took_lock.append(acquired)
            if acquired:
                lock.release()
                assert outcome_kind(receiver.apply_remote("tree", update, b"", source.node_id)) == "accepted"
        finally:
            attempted.set()
    assert not local.fs.listdir(other, "")
    other_lock = local.fs._space_lock(other)
    monkeypatch.setattr(Path, "unlink", pause_unlink)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sender = pool.submit(sync_catalog)
        assert local.runtime.purge_space(target)["purged"]
        sender.result(timeout=5)
    assert took_lock == [False]
    assert not local.fs.listdir(other, "")
    outcome = receiver.apply_remote("tree", update, b"", source.node_id)
    assert outcome_kind(outcome) == "accepted"
    assert local.fs.stat(other, "new.bin").content_state == "pending"


def test_fetch_pin_after_the_node_check_protects_the_bytes(peers, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import reclaims

    local = peers.add("local", OWNER)
    source = peers.add("source", "user:source")
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "local.bin", PAYLOAD).blob_hash
    other = source.fs.create_space("supplier").space_id
    _join(source, local, other)
    assert source.runtime.blobs.put(other, PAYLOAD, reason="own-write") == digest
    assert not local.fs.listdir(other, "")
    blobs = local.runtime.blobs
    put = blobs.put
    reclaim = blobs.try_reclaim
    fetched, allow_pin, pinned = Event(), Event(), Event()

    def pin(space, payload, *, reason):
        assert reason == "replica"
        fetched.set()
        assert allow_pin.wait(5)
        result = put(space, payload, reason=reason)
        pinned.set()
        return result

    def after_node_check(unused, retained, deadline):
        assert unused == (digest,) and not retained
        allow_pin.set()
        assert pinned.wait(5)
        return reclaim(unused, retained, deadline)

    monkeypatch.setattr(blobs, "put", pin)
    monkeypatch.setattr(blobs, "try_reclaim", after_node_check)
    monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fetch = pool.submit(local.runtime.fetch_blob, other, digest)
        try:
            assert fetched.wait(5)
            assert local.runtime.purge_space(target)["purged"]
            assert pinned.is_set()
        finally:
            allow_pin.set()
        assert fetch.result(timeout=5) == PAYLOAD
    assert blobs.get(other, digest) == PAYLOAD
    assert blobs.references(digest=digest) == ((other, digest, "replica"),)
    assert blobs.reclaim_candidates() == ()


@pytest.mark.parametrize("replicated", [False, True])
def test_permanent_removal_resubmits_a_rowless_digest_after_it_was_kept(peers, replicated):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "local.bin", PAYLOAD).blob_hash
    other = source.fs.create_space("last catalog reference").space_id
    source.fs.write_bytes(other, "shared.bin", PAYLOAD)
    _join(source, local, other)
    blobs = local.runtime.blobs
    assert local.runtime.purge_space(target)["purged"]
    assert blobs.reclaim_candidates() == ()
    assert blobs.references(digest=digest) == ()
    assert blobs.contains(digest)
    if replicated:
        source.fs.remove(other, "shared.bin", permanent=True)
        local.sync(other).sync_from(source.node_id)
    else:
        local.fs.remove(other, "shared.bin", permanent=True)
    assert not local.fs.listdir(other, "")
    assert blobs.reclaim_candidates() == (digest,)
    assert not local.reopen().blobs.contains(digest)


def test_reclaim_defers_if_another_space_is_creating_under_the_facade_lock(peers, monkeypatch):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    target = local.fs.create_space("cleanup").space_id
    digest = runtime.blobs.put(target, PAYLOAD, reason="test")
    runtime.blobs.queue_reclaims(target, (digest,))
    factory = local.fs._store_factory
    entered, release = Event(), Event()

    def open_store(*args):
        entered.set()
        assert release.wait(5)
        return factory(*args)

    monkeypatch.setattr(local.fs, "_store_factory", open_store)
    with ThreadPoolExecutor(max_workers=2) as pool:
        create = pool.submit(local.fs.create_space, "slow creation")
        assert entered.wait(5)
        try:
            pool.submit(runtime._retry_blob_reclaims).result(timeout=2)
            assert runtime.blobs.contains(digest)
        finally:
            release.set()
        create.result(timeout=5)

    def reclaimed():
        runtime._retry_blob_reclaims()
        assert not runtime.blobs.contains(digest)

    eventually(reclaimed)


@pytest.mark.parametrize("stop", ["release-transaction", "unlink", "directory-fsync"])
def test_reclaim_recovers_after_interruption(peers, monkeypatch, stop):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
    from mobe.core.edge.adapters.storage.replicated_spaces.storage import blobs as blob_module

    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash
    path = runtime.blobs._path(digest)
    ledger = runtime.blobs._store.refs_path
    unlink = Path.unlink
    sync_directory = blob_module.fsync_directory

    def interrupted_unlink(item, *args, **kwargs):
        if item == path:
            raise OSError("stopped before unlink")
        return unlink(item, *args, **kwargs)

    def interrupted_fsync(directory, **kwargs):
        if directory == path.parent:
            raise OSError("stopped after unlink")
        return sync_directory(directory, **kwargs)

    with monkeypatch.context() as patch:
        if stop == "release-transaction":
            with sqlite3.connect(ledger) as db:
                db.execute("CREATE TRIGGER interrupted BEFORE DELETE ON blob_refs BEGIN SELECT RAISE(ABORT, 'stop'); END")
            with pytest.raises(OrgFsError, match="space-purge-incomplete"):
                runtime.purge_space(space)
            assert runtime._intent_path(space).exists()
            assert runtime.blobs.references(space, digest)
            assert runtime.blobs.reclaim_candidates() == ()
            with sqlite3.connect(ledger) as db:
                db.execute("DROP TRIGGER interrupted")
        else:
            if stop == "unlink":
                patch.setattr(Path, "unlink", interrupted_unlink)
            else:
                patch.setattr(blob_module, "fsync_directory", interrupted_fsync)
            assert runtime.purge_space(space)["purged"]
            assert not runtime._intent_path(space).exists()
            assert not runtime.blobs.references(space, digest)
            assert runtime.blobs.reclaim_candidates() == (digest,)
        assert path.exists() is (stop != "directory-fsync")
    resumed = local.reopen()
    assert not path.exists()
    assert resumed.blobs.reclaim_candidates() == ()
    assert not resumed._intent_path(space).exists()


@pytest.mark.parametrize("reopen", [False, True])
def test_purge_recovers_after_detach_before_saving_the_detached_intent(peers, monkeypatch, reopen):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash
    runtime.blobs.release(space, digest)
    write_intent = runtime._write_space_purge_intent

    def stop_after_detach(space_id, state, digests=()):
        if state == "detached":
            raise OSError("interrupted after detaching the projection")
        write_intent(space_id, state, digests)

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_write_space_purge_intent", stop_after_detach)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            runtime.purge_space(space)
    assert not local.fs.spaces()
    assert runtime._read_space_purge_intent(space).cleanup_digests == (digest,)
    assert runtime.blobs.contains(digest)
    if reopen:
        runtime = local.reopen()
    else:
        assert runtime.purge_space(space)["purged"]
    assert not runtime.blobs.contains(digest)
    assert not runtime._intent_path(space).exists()


def test_file_removal_keeps_its_independent_temporary_pin_until_expiry(peers):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("temporary and file").space_id
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash
    mesh = local.sync(space)
    assert mesh._put_temporary_blob(PAYLOAD) == digest
    local.fs.remove(space, "local.bin", permanent=True)
    runtime._retry_blob_reclaims()
    assert runtime.blobs.references(space, digest) == ((space, digest, "sync"),)
    assert runtime.blobs.contains(digest)
    mesh._expire_temporary_blobs(mesh._temporary_blobs[digest] + 1)
    assert not runtime.blobs.contains(digest)


def test_opening_a_space_still_uses_its_state_command(peers, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _LoadSpace

    local = peers.add("local", OWNER)
    space = local.fs.create_space("existing").space_id
    execute = local.fs._execute_space_operation
    loaded = []

    def record(operation):
        if isinstance(operation, _LoadSpace):
            loaded.append(operation.space_id)
        return execute(operation)

    monkeypatch.setattr(local.fs, "_execute_space_operation", record)
    assert local.fs.load_space(space).space_id == space
    assert loaded == [space]


def test_empty_maintenance_does_not_enter_reclamation(peers, monkeypatch):
    runtime = peers.add("local", OWNER).runtime

    def unexpected_work(*_args):
        pytest.fail("empty reclamation reached the blob lane or directory inventory")

    monkeypatch.setattr(runtime.blobs, "reclaim_candidates", unexpected_work)
    monkeypatch.setattr(runtime, "_check_blob_space_directories", unexpected_work)
    runtime._maintain_spaces(0)


def test_reclaim_does_not_unlink_after_queued_work_is_cancelled(peers, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import reclaims

    local = peers.add("local", OWNER)
    runtime = local.runtime
    target = local.fs.create_space("cleanup").space_id
    digest = runtime.blobs.put(target, PAYLOAD, reason="test")
    runtime.blobs.queue_reclaims(target, (digest,))
    authority = runtime.blobs
    execute = authority._execute_reclaim
    entered, release = Event(), Event()

    def pause_before_unlink(operation):
        entered.set()
        assert release.wait(5)
        return execute(operation)

    monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 0.2)
    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(authority, "_execute_reclaim", pause_before_unlink)
        attempt = pool.submit(runtime._retry_blob_reclaims)
        try:
            assert entered.wait(5)
            attempt.result(timeout=2)
            assert authority._path(digest).exists()
        finally:
            release.set()
        assert authority.contains(digest)
        assert authority.reclaim_candidates() == (digest,)
    runtime._retry_blob_reclaims()
    assert not authority.contains(digest)


def test_reclaim_keeps_bytes_when_disk_inventory_cannot_stat_an_entry(peers, monkeypatch):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("cleanup").space_id
    digest = runtime.blobs.put(space, PAYLOAD, reason="test")
    runtime.blobs.queue_reclaims(space, (digest,))
    unreadable = local.spaces_root / str(uuid4())
    unreadable.mkdir()
    lstat = Path.lstat

    def refuse_stat(path):
        if path == unreadable:
            raise PermissionError("unreadable inventory entry")
        return lstat(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", refuse_stat)
        runtime._retry_blob_reclaims()
    assert runtime.blobs.contains(digest)
    assert runtime.blobs.reclaim_candidates() == (digest,)
    unreadable.rmdir()
    runtime._retry_blob_reclaims()
    assert not runtime.blobs.contains(digest)
