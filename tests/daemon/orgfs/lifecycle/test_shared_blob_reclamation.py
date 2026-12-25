from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from threading import Event, get_ident
import time
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import outcome_kind
from tests.daemon.orgfs.runtime_state.support import Peers, create_listed_space, eventually, pending_reclaims, reclaim_until, reopen_and_reclaim


PAYLOAD = b"\x00shared file"
OWNER = "user:owner"


@pytest.fixture
def peers(tmp_path):
    fleet = Peers(tmp_path)
    try:
        yield fleet
    finally:
        fleet.close()


@pytest.fixture
def offline_runtime(tmp_path):
    from mobe.core.app.actor_custody import ActorHostCustody
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
    from tests.daemon.orgfs.runtime_state.support import module_actor_host_registry

    runtime = OrgFsRuntime(
        tmp_path / "local", node_id="local", author=OWNER,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
    )
    try:
        yield runtime
    finally:
        runtime.close()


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
    reclaim_until(local.runtime, lambda: local.runtime.blobs.pending_reclaim_count() == 0)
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
            seen, expected = [], {"busy": "space-busy", "joining": "join-in-progress", "suspect": "space-unreadable"}
            reclaim_until(runtime, lambda: expected.get(condition, "space-" + condition) in seen, reasons=seen)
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
    if condition == "refused":
        seen = []
        reclaim_until(runtime, lambda: "space-refused" in seen, attempt=lambda: runtime._maintain_spaces(0), reasons=seen)
        assert runtime.blobs.contains(digest) and pending_reclaims(runtime.blobs) == (digest,)
        assert local.reopen().purge_space(other)["purged"]
        runtime = local.runtime
    reclaim_until(runtime, lambda: not runtime.blobs.contains(digest), attempt=lambda: runtime._maintain_spaces(0))


@pytest.mark.parametrize("fault", ["startup", "runtime"])
def test_shared_rowless_file_survives_purge_while_catalog_is_unreadable(peers, monkeypatch, fault):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
    from mobe.kernel import ipc_errors

    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "local.bin", PAYLOAD).blob_hash
    other = source.fs.create_space("shared").space_id
    source.fs.write_bytes(other, "shared.bin", PAYLOAD)
    _join(source, local, other)
    source.close()
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    assert local.runtime.blobs.references(digest=digest) == ((target, digest, "own-write"),)

    def unreadable(*_args):
        raise TimeoutError("catalog device is unreadable")

    with monkeypatch.context() as patch:
        if fault == "startup":
            delta = local.spaces_root / other / "tree.delta"
            read = Path.read_bytes
            patch.setattr(Path, "read_bytes", lambda path: unreadable() if path == delta else read(path))
            runtime = local.reopen()
            assert local.fs.has_refused_space(other)
        else:
            runtime = local.runtime
            registry = local.fs._registry(other)
            patch.setattr(registry.store, "commit", unreadable)
            factory = local.fs._store_factory
            patch.setattr(local.fs, "_store_factory", lambda sid, create: unreadable() if sid == other else factory(sid, create))
            with pytest.raises(OrgFsError) as failure:
                local.fs.mkdir(other, "runtime-failure")
            assert failure.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
            assert registry.broken
            with pytest.raises(OrgFsError, match="unavailable"):
                local.fs.mkdir(other, "still-unreadable")
        assert runtime.purge_space(target)["purged"]
        reason = "space-refused" if fault == "startup" else "space-unreadable"
        seen = []
        reclaim_until(runtime, lambda: reason in seen, attempt=lambda: runtime._maintain_spaces(0), reasons=seen)
        assert runtime.blobs.references(digest=digest) == ()
        assert pending_reclaims(runtime.blobs) == (digest,)
        assert runtime.blobs.contains(digest)

    runtime = local.reopen()
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    assert runtime.blobs.references(digest=digest) == ()
    reclaim_until(runtime, lambda: runtime.blobs.pending_reclaim_count() == 0)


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
    reclaim_until(local.runtime, lambda: not local.runtime.blobs.contains(digest))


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
    path = local.runtime.blobs._path(digest)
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
        reclaim_until(local.runtime, entered.is_set)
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

    def after_node_check(unused, retained, deadline, **kwargs):
        assert unused == (digest,) and not retained
        allow_pin.set()
        assert pinned.wait(5)
        return reclaim(unused, retained, deadline, **kwargs)

    monkeypatch.setattr(blobs, "put", pin)
    monkeypatch.setattr(blobs, "try_reclaim", after_node_check)
    monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fetch = pool.submit(local.runtime.fetch_blob, other, digest)
        try:
            assert fetched.wait(5)
            assert local.runtime.purge_space(target)["purged"]
            reclaim_until(local.runtime, pinned.is_set)
        finally:
            allow_pin.set()
        assert fetch.result(timeout=5) == PAYLOAD
    assert blobs.get(other, digest) == PAYLOAD
    assert blobs.references(digest=digest) == ((other, digest, "replica"),)
    reclaim_until(local.runtime, lambda: blobs.pending_reclaim_count() == 0)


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
    reclaim_until(local.runtime, lambda: blobs.pending_reclaim_count() == 0)
    assert blobs.references(digest=digest) == ()
    assert blobs.contains(digest)
    if replicated:
        source.fs.remove(other, "shared.bin", permanent=True)
        local.sync(other).sync_from(source.node_id)
    else:
        local.fs.remove(other, "shared.bin", permanent=True)
    assert not local.fs.listdir(other, "")
    assert pending_reclaims(blobs) == (digest,)
    reopen_and_reclaim(local, blobs._path(digest))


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
    unlink, interruptions = Path.unlink, []
    sync_directory = blob_module.fsync_directory

    def interrupted_unlink(item, *args, **kwargs):
        if item == path:
            interruptions.append(stop)
            raise OSError("stopped before unlink")
        return unlink(item, *args, **kwargs)

    def interrupted_fsync(directory, **kwargs):
        if directory == path.parent:
            interruptions.append(stop)
            raise OSError("stopped after unlink")
        return sync_directory(directory, **kwargs)

    with monkeypatch.context() as patch:
        if stop == "release-transaction":
            row_only = runtime.blobs.put(space, b"ledger-only candidate", reason="test")
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute("CREATE TRIGGER interrupted BEFORE DELETE ON blob_refs BEGIN SELECT RAISE(ABORT, 'stop'); END")
            with pytest.raises(OrgFsError, match="space-purge-incomplete"):
                runtime.purge_space(space)
            assert runtime._intent_path(space).exists()
            assert runtime.blobs.references(space, digest) and runtime.blobs.references(space, row_only)
            assert pending_reclaims(runtime.blobs) == (digest,)
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute("DROP TRIGGER interrupted")
        else:
            if stop == "unlink":
                patch.setattr(Path, "unlink", interrupted_unlink)
            else:
                patch.setattr(blob_module, "fsync_directory", interrupted_fsync)
            assert runtime.purge_space(space)["purged"]
            reclaim_until(runtime, lambda: bool(interruptions))
            assert not runtime._intent_path(space).exists()
            assert not runtime.blobs.references(space, digest)
            assert pending_reclaims(runtime.blobs) == (digest,)
        assert path.exists() is (stop != "directory-fsync")
    resumed = reopen_and_reclaim(local, path)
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

    def stop_after_detach(space_id, state, *args):
        if state == "detached":
            raise OSError("interrupted after detaching the projection")
        write_intent(space_id, state, *args)

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_write_space_purge_intent", stop_after_detach)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            runtime.purge_space(space)
    assert not local.fs.spaces()
    assert runtime._read_space_purge_intent(space).cleanup_digests == ()
    runtime._retry_blob_reclaims()
    assert pending_reclaims(runtime.blobs) == (digest,)
    assert runtime.blobs.contains(digest)
    if reopen:
        runtime = local.reopen()
    else:
        assert runtime.purge_space(space)["purged"]
    reclaim_until(runtime, lambda: not runtime.blobs.contains(digest))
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
    reclaim_until(runtime, lambda: not runtime.blobs.contains(digest))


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
        attempt = pool.submit(reclaim_until, runtime, entered.is_set, timeout=4)
        attempt.add_done_callback(lambda _: entered.set())
        try:
            assert entered.wait(5)
            attempt.result(timeout=2)
            assert authority._path(digest).exists()
        finally:
            release.set()
        assert authority.contains(digest)
        assert pending_reclaims(authority) == (digest,)
    reclaim_until(runtime, lambda: not authority.contains(digest))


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
        seen = []
        reclaim_until(runtime, lambda: "PermissionError" in seen, reasons=seen)
    assert runtime.blobs.contains(digest)
    assert pending_reclaims(runtime.blobs) == (digest,)
    unreadable.rmdir()
    reclaim_until(runtime, lambda: not runtime.blobs.contains(digest))


@pytest.mark.parametrize("cutpoint", ["accepted", "waiting", "unlink"])
def test_interrupted_reclamation_keeps_its_unlink_fence(offline_runtime, monkeypatch, cutpoint):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import reclaims
    from mobe.core.edge.adapters.storage.replicated_spaces.storage.blob_authority import _ReclaimBlobs
    from mobe.kernel import AdmissionResult

    runtime = offline_runtime
    space = create_listed_space(runtime, "cleanup")
    authority = runtime.blobs
    digest = authority.put(space, PAYLOAD, reason="test")
    authority.queue_reclaims(space, (digest,))
    path = authority._path(digest)
    execute = authority._execute_reclaim
    cell_type = type(authority._cell)
    tell = cell_type.tell
    entered, release, exiting = Event(), Event(), Event()
    caller = None

    def pause_worker(operation):
        if cutpoint != "unlink":
            entered.set()
            assert release.wait(5)
        return execute(operation)

    unlink = Path.unlink

    def pause_unlink(item, *args, **kwargs):
        if cutpoint == "unlink" and item == path:
            entered.set()
            assert release.wait(5)
        return unlink(item, *args, **kwargs)

    class InterruptWait:
        def __init__(self, event):
            self.event = event

        def wait(self, timeout):
            assert entered.wait(5)
            raise KeyboardInterrupt

        def set(self):
            self.event.set()

    class ObserveFence:
        def __init__(self, lock):
            self.lock = lock

        def __enter__(self):
            if get_ident() == caller:
                exiting.set()
            return self.lock.__enter__()

        def __exit__(self, *args):
            return self.lock.__exit__(*args)

    def interrupt_delivery(cell, command):
        nonlocal caller
        operation = getattr(command, "operation", None)
        if cell is not authority._cell or not isinstance(operation, _ReclaimBlobs):
            return tell(cell, command)
        caller = get_ident()
        if cutpoint != "accepted":
            operation.unlinked = InterruptWait(operation.unlinked)
        operation.fence = ObserveFence(operation.fence)
        result = tell(cell, command)
        assert result is AdmissionResult.ACCEPTED
        if cutpoint == "accepted":
            assert entered.wait(5)
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 5)
    monkeypatch.setattr(authority, "_execute_reclaim", pause_worker)
    monkeypatch.setattr(Path, "unlink", pause_unlink)
    monkeypatch.setattr(cell_type, "tell", interrupt_delivery)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(runtime._retry_blob_reclaims)
        attempt.add_done_callback(lambda _: exiting.set())
        try:
            assert exiting.wait(5)
            if cutpoint == "unlink":
                lock = runtime.facade._space_locks[space]
                acquired = lock.acquire(blocking=False)
                if acquired:
                    lock.release()
                assert not acquired
                assert path.exists()
            else:
                with pytest.raises(KeyboardInterrupt):
                    attempt.result(timeout=2)
                assert path.exists()
        finally:
            release.set()
        with pytest.raises(KeyboardInterrupt):
            attempt.result(timeout=5)
        assert authority.contains(digest) is (cutpoint != "unlink")


@pytest.mark.parametrize("projection_step", ["_rematerialize", "_refresh_versions"])
def test_failed_projection_load_is_retried_and_keeps_shared_bytes(peers, monkeypatch, projection_step):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "local.bin", PAYLOAD).blob_hash
    other = source.fs.create_space("shared").space_id
    source.fs.write_bytes(other, "shared.bin", PAYLOAD)
    _join(source, local, other)
    assert not local.runtime.blobs.references(other, digest)
    source.close()
    path = local.spaces_root / other
    hidden = path.parent.parent / "hidden-space"
    local.close()
    path.rename(hidden)
    runtime = local.reopen()
    hidden.rename(path)
    assert runtime.purge_space(target)["purged"]

    def fail_projection(*args):
        raise OSError("projection did not finish")

    with monkeypatch.context() as patch:
        patch.setattr(local.fs, projection_step, fail_projection)
        with pytest.raises(OSError, match="projection did not finish"):
            local.fs.load_space(other)
    runtime._retry_blob_reclaims()
    assert runtime.blobs.contains(digest)
    assert pending_reclaims(runtime.blobs) == (digest,)
    assert other not in local.fs._spaces
    assert other not in local.fs._registries
    assert other not in runtime.stores
    local.fs.load_space(other)
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    reclaim_until(runtime, lambda: runtime.blobs.pending_reclaim_count() == 0)
    local.reopen()
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD


@pytest.mark.parametrize("action", ["purge", "leave"])
@pytest.mark.parametrize("damage", ["legacy", "invalid", "missing-meta", "unavailable", "admission", "update"])
def test_prepared_cleanup_finishes_when_target_cannot_be_loaded(peers, monkeypatch, action, damage):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
    from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths

    local = peers.add("local", OWNER)
    if action == "purge":
        space = local.fs.create_space("cleanup").space_id

        def cleanup():
            local.runtime.purge_space(space)
    else:
        source = peers.add("source", "user:source")
        space = str(uuid4())
        org = "group-" + space
        source.fs.create_space(org, space_id=space)
        acl = source.fs.create_space(org + "-acl").space_id
        source.fs.update_space_meta(space, {"aclSpaceId": acl})
        _join(source, local, space)
        _join(source, local, acl)
        source.close()

        def cleanup():
            local.runtime.discard_member_replicas(org, space, acl, expected_owner=source.author, operation_id="prepared")

    def interrupt(*args):
        raise OSError("stopped after prepared intent")

    runtime = local.runtime
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_finish_space_purge", interrupt)
        with pytest.raises((OrgFsError, OSError)):
            cleanup()
    intent = runtime._intent_path(space)
    assert json.loads(intent.read_text())["state"] == "prepared"
    local.close()
    path = local.spaces_root / space
    if damage == "legacy":
        (path / "space.json").unlink()
        (path / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
    elif damage == "invalid":
        (path / "space.json").write_bytes(b"{")
    elif damage == "missing-meta":
        for file in document_paths(path, "meta"):
            file.unlink(missing_ok=True)
    elif damage == "admission":
        (path / "admission.json").write_bytes(b"{")
    elif damage == "update":
        from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import encode_record

        delta = document_paths(path, "tree")[1]
        delta.write_bytes(delta.read_bytes() + encode_record(b"\xff"))
    else:
        facade_type = type(runtime.facade)
        from functools import wraps

        load = facade_type._load_space

        @wraps(load)
        def refuse(facade, space_id):
            if space_id == space:
                facade.refuse_space(space, "unavailable", {"reason": "unreadable"})
                raise OrgFsError("unavailable", {"reason": "unreadable"})
            return load(facade, space_id)

        monkeypatch.setattr(facade_type, "_load_space", refuse)
    for restart in range(2):
        runtime = local.reopen()
        assert not path.exists()
        assert not intent.exists()
        assert not runtime.blobs.references(space, digest)
        if damage == "unavailable" and restart == 0:
            assert runtime.blobs.contains(digest)
            assert pending_reclaims(runtime.blobs) == (digest,)
        else:
            reclaim_until(runtime, lambda: not runtime.blobs.contains(digest))
        if action == "leave":
            assert json.loads(runtime._member_departure_path(space).read_text())["complete"]
    assert [fields["spaceId"] for name, fields in local.events.seen if name == "orgfs.space-purge.projection-unreadable"] == [space]


def test_slow_directory_checks_leave_time_to_reclaim(offline_runtime, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import reclaims
    from mobe.core.edge.adapters.storage.replicated_spaces.storage import blob_authority
    from tests.daemon.orgfs.known_spaces.support import seed_inventory

    runtime = offline_runtime
    seed_inventory(runtime.state_dir)
    runtime._known_spaces = blob_authority.KnownSpaceInventory()
    runtime._known_spaces.complete = True
    space = runtime.facade.create_space("cleanup").space_id
    seed_inventory(runtime.state_dir, space)
    digest = runtime.blobs.put(space, PAYLOAD, reason="test")
    runtime.blobs.queue_reclaims(space, (digest,))
    elapsed = 0
    check = runtime._check_blob_space_directories

    def slow_directory():
        nonlocal elapsed
        check()
        elapsed += 1

    from types import SimpleNamespace

    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed)
    monkeypatch.setattr(reclaims, "time", clock)
    monkeypatch.setattr(blob_authority, "time", clock)
    monkeypatch.setattr(runtime, "_check_blob_space_directories", slow_directory)
    reclaim_until(runtime, lambda: not runtime.blobs.contains(digest))


def test_reclaim_continues_after_one_failed_unlink(offline_runtime, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import reclaims

    runtime = offline_runtime
    space = create_listed_space(runtime, "cleanup")
    first, *others = sorted(runtime.blobs.put(space, data, reason="test") for data in (b"one", b"two", b"three", b"four", b"five"))
    runtime.blobs.queue_reclaims(space, (first, *others))
    unlink = Path.unlink
    read_page = runtime.blobs._store.reclaim_candidates
    pages = []

    def fail_one(path, *args, **kwargs):
        if path == runtime.blobs._path(first):
            raise PermissionError("first candidate cannot be removed")
        return unlink(path, *args, **kwargs)

    def record_page(after, limit):
        pages.append((after, limit))
        return read_page(after, limit)

    with monkeypatch.context() as patch:
        patch.setattr(reclaims, "_RECLAIM_BATCH", 2)
        patch.setattr(reclaims, "_RECLAIM_WINDOW", 1)
        patch.setattr(runtime.blobs._store, "reclaim_candidates", record_page)
        patch.setattr(Path, "unlink", fail_one)
        runtime._retry_blob_reclaims()
    assert pages == [("", 2), (first, 2), (others[2], 2), (others[3], 1), ("", 1)]
    assert runtime.blobs.contains(first)
    assert not any(runtime.blobs.contains(digest) for digest in others)
    assert pending_reclaims(runtime.blobs) == (first,)
    reclaim_until(runtime, lambda: not runtime.blobs.contains(first))


def test_blob_reclaim_uses_a_page_that_arrived_after_the_wait_budget(offline_runtime, monkeypatch):
    runtime = offline_runtime
    authority = runtime.blobs
    space = create_listed_space(runtime, "cleanup")
    digest = authority.put(space, PAYLOAD, reason="test")
    authority.queue_reclaims(space, (digest,))
    read_page = authority._store.reclaim_candidates
    entered, release = Event(), Event()
    reads = []

    def late_page(*args):
        reads.append(args)
        entered.set()
        assert release.wait(5)
        return read_page(*args)

    monkeypatch.setattr(authority._store, "reclaim_candidates", late_page)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(runtime._retry_blob_reclaims)
        try:
            assert entered.wait(5)
            attempt.result(timeout=2)
            assert authority._path(digest).exists()
        finally:
            release.set()
    assert authority.contains(digest)
    reclaim_until(runtime, lambda: not authority.contains(digest))
    assert len(reads) == 1


def test_refused_space_defers_before_reading_the_candidates(peers, monkeypatch):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("cleanup").space_id
    digest = runtime.blobs.put(space, PAYLOAD, reason="test")
    runtime.blobs.queue_reclaims(space, (digest,))
    refused = str(uuid4())
    (local.spaces_root / refused).mkdir()
    local.fs.refuse_space(refused, "unavailable", {})

    reads = []
    read_page = runtime.blobs._store.reclaim_candidates

    def record_list(*args):
        reads.append(args)
        return read_page(*args)

    monkeypatch.setattr(runtime.blobs._store, "reclaim_candidates", record_list)
    seen = []
    reclaim_until(runtime, lambda: "space-refused" in seen, reasons=seen)
    assert runtime.blobs.contains(digest)
    assert reads == []


def test_detached_intent_is_empty_after_releasing_ledger_rows(peers, monkeypatch):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash

    def stop_after_release(*args):
        raise OSError("interrupted after releasing the ledger")

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_space_purge_readback", stop_after_release)
        with pytest.raises(OrgFsError, match="space-purge-incomplete"):
            runtime.purge_space(space)
    intent = json.loads(runtime._intent_path(space).read_text())
    assert intent["state"] == "detached"
    assert intent["cleanupDigests"] == []
    assert not runtime.blobs.references(space, digest)
    assert pending_reclaims(runtime.blobs) == (digest,)
    runtime = reopen_and_reclaim(local, runtime.blobs._path(digest))
    assert not runtime._intent_path(space).exists()


def test_purge_candidates_are_kept_while_target_is_still_published(peers, monkeypatch):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(space, "local.bin", PAYLOAD).blob_hash
    authority = runtime.blobs
    authority.release(space, digest)
    queue = authority.queue_reclaims
    checked = []

    def check_before_drop(space_id, candidates):
        queue(space_id, candidates)
        if space_id is None and candidates:
            assert space in local.fs._spaces
            runtime._retry_blob_reclaims()
            assert pending_reclaims(authority) == (digest,)
            assert authority.contains(digest)
            checked.append(digest)

    monkeypatch.setattr(authority, "queue_reclaims", check_before_drop)
    assert runtime.purge_space(space)["purged"]
    assert checked == [digest]
    reclaim_until(runtime, lambda: not authority.contains(digest))


def test_reopen_reads_digests_from_an_old_detached_intent(peers):
    local = peers.add("local", OWNER)
    runtime = local.runtime
    space = str(uuid4())
    digest = runtime.blobs.put(space, PAYLOAD, reason="test")
    runtime.blobs.release(space, digest)
    intent = runtime._intent_path(space)
    intent.parent.mkdir(parents=True, exist_ok=True)
    intent.write_text(json.dumps({"schemaVersion": 2, "spaceId": space, "state": "detached", "cleanupDigests": [digest]}))
    runtime = reopen_and_reclaim(local, runtime.blobs._path(digest))
    assert not intent.exists()
    assert pending_reclaims(runtime.blobs) == ()
