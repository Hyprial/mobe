from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sys
from threading import Event, get_ident
import time
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime, reclaims
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import encode_record
from mobe.core.edge.adapters.storage.replicated_spaces.storage import blob_authority, blobs
from mobe.core.edge.adapters.storage.replicated_spaces.sync.interface import outcome_kind
from mobe.kernel import ipc_errors
from tests.daemon.orgfs.lifecycle.test_shared_blob_reclamation import (
    OWNER,
    PAYLOAD,
    _join,
    offline_runtime as offline_runtime,
    peers as peers,
)
from tests.daemon.orgfs.runtime_state.support import create_listed_space, pending_reclaims, reclaim_until


@pytest.mark.parametrize("restart", [True, False], ids=["restart", "reload"])
def test_repaired_space_catalog_allows_unused_blob_reclamation(peers, restart):
    local = peers.add("local", OWNER)
    target = local.fs.create_space("cleanup").space_id
    digest = local.fs.write_bytes(target, "local.bin", PAYLOAD).blob_hash
    other = local.fs.create_space("repairable").space_id
    local.close()
    admission = local.spaces_root / other / "admission.json"
    admission.write_bytes(b"{")
    runtime = local.reopen()
    assert local.fs.has_refused_space(other)
    assert runtime.purge_space(target)["purged"]
    assert pending_reclaims(runtime.blobs) == (digest,)
    assert runtime.blobs.contains(digest)
    admission.unlink()
    if restart:
        runtime = local.reopen()
    else:
        assert local.fs.load_space(other).space_id == other
    assert not local.fs.has_refused_space(other)
    reclaim_until(runtime, lambda: not runtime.blobs.contains(digest))
    assert pending_reclaims(runtime.blobs) == ()


@pytest.mark.parametrize(("damage", "reason"), [
    ("admission", "invalid-admission-record"),
    ("tree", "undecodable-update"),
    ("meta", "undecodable-update"),
    ("header", "corrupt-file"),
    ("legacy", "legacy-journal"),
])
def test_moving_a_refused_catalog_keeps_shared_and_unused_bytes_until_restart(peers, damage, reason):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    target = local.fs.create_space("cleanup").space_id
    shared = local.fs.write_bytes(target, "shared.bin", PAYLOAD).blob_hash
    unused = local.fs.write_bytes(target, "unused.bin", b"unreferenced bytes").blob_hash
    other = source.fs.create_space("shared").space_id
    source.fs.write_bytes(other, "shared.bin", PAYLOAD)
    _join(source, local, other)
    source.close()
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    assert local.runtime.blobs.references(digest=shared) == ((target, shared, "own-write"),)

    local.close()
    directory = local.spaces_root / other
    away = local.spaces_root.with_name("repair")
    if damage == "admission":
        filename = "admission.json"
        original = None
        (directory / filename).write_bytes(b"{")
    elif damage == "legacy":
        filename = "space.json"
        original = (directory / filename).read_bytes()
        (directory / filename).unlink()
        (directory / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
    else:
        filename = f"{'tree' if damage == 'header' else damage}.delta"
        original = (directory / filename).read_bytes()
        (directory / filename).write_bytes(
            b"foreign header data" if damage == "header" else original + encode_record(b"\xff")
        )
    runtime = local.reopen()
    with pytest.raises(OrgFsError) as refusal:
        local.fs.space_meta(other)
    assert refusal.value.details["reason"] == reason
    directory.rename(away)
    assert runtime.purge_space(target)["purged"]
    seen = []
    reclaim_until(runtime, lambda: "space-refused" in seen, attempt=lambda: runtime._maintain_spaces(0), reasons=seen)
    assert runtime.blobs.references(digest=shared) == ()
    assert runtime.blobs.contains(shared)
    assert runtime.blobs.contains(unused)
    assert set(pending_reclaims(runtime.blobs)) == {shared, unused}
    assert local.fs.has_refused_space(other)

    if original is None:
        (away / filename).unlink()
    else:
        (away / filename).write_bytes(original)
    if damage == "legacy":
        (away / "journal.sqlite3").unlink()
    away.rename(directory)
    runtime = local.reopen()
    assert not local.fs.has_refused_space(other)
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    assert runtime.blobs.references(digest=shared) == ()
    reclaim_until(runtime, lambda: not runtime.blobs.contains(unused))
    assert pending_reclaims(runtime.blobs) == ()


@pytest.mark.parametrize("operation", ["create", "join"])
@pytest.mark.parametrize("damage", ["admission", "legacy"])
def test_moved_refused_id_cannot_be_created_or_joined_until_restart(peers, operation, damage):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    other = source.fs.create_space("shared").space_id
    _join(source, local, other)
    target = local.fs.create_space("cleanup").space_id
    local.fs.write_bytes(target, "unused.bin", PAYLOAD)
    local.close()
    directory = local.spaces_root / other
    if damage == "admission":
        (directory / "admission.json").write_bytes(b"{")
        code, reason = "unavailable", "invalid-admission-record"
    else:
        (directory / "space.json").unlink()
        (directory / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
        code, reason = ipc_errors.ORGFS_LAYOUT_UNSUPPORTED, "legacy-journal"
    runtime = local.reopen()
    assert local.fs.has_refused_space(other)
    directory.rename(local.spaces_root.with_name("removed"))
    assert runtime.purge_space(target)["purged"]
    runtime._maintain_spaces(0)

    def allocate():
        if operation == "create":
            return local.fs.create_space("new", space_id=other)
        return local.fs.join(other, timeout=6)

    with pytest.raises(OrgFsError) as refusal:
        allocate()
    assert (refusal.value.code, refusal.value.details["reason"]) == (code, reason)
    if damage == "legacy":
        assert refusal.value.message.endswith("; restart the daemon after migration")
        assert "remov" not in refusal.value.message
    else:
        assert "put it back, and then restart the daemon" in refusal.value.message
        assert refusal.value.message.endswith("do not remove it unless this copy is no longer needed")
    assert not directory.exists()
    runtime = local.reopen()
    with pytest.raises(OrgFsError) as listed:
        allocate()
    assert listed.value.details["reason"] == "space-inventory-unavailable"
    assert runtime.purge_space(other)["purged"]
    assert allocate().space_id == other


def test_interrupt_at_reclaim_cleanup_preserves_remote_commit_order(peers, monkeypatch):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    other = source.fs.create_space("other").space_id
    _join(source, local, other)
    peers.disconnect(source)
    source.fs.write_bytes(other, "new.bin", PAYLOAD)
    update = source.fs._registry(other).tree.get_update()
    local.close()
    source.close()
    with closing(OrgFsRuntime(local.state_dir, node_id=local.node_id, author=OWNER)) as runtime:
        facade = runtime.facade
        target = create_listed_space(runtime, "cleanup")
        authority = runtime.blobs
        digest = authority.put(target, PAYLOAD, reason="test")
        authority.queue_reclaims(target, (digest,))
        path = authority._path(digest)
        receiver = facade.sync_host(other)
        assert not facade.listdir(other, "")
        store = facade._registry(other).store
        commit, unlink, call = store.commit, Path.unlink, authority._call
        entered, release, caller_at_fence, committed = Event(), Event(), Event(), Event()
        bytes_at_commit = []
        caller = None
        timed_out = interrupted = False

        def pause_unlink(item, *args, **kwargs):
            if item == path:
                entered.set()
                assert release.wait(5)
            return unlink(item, *args, **kwargs)

        def observe_commit(batch):
            result = commit(batch)
            if any(key == "tree" for key, _ in batch.appends):
                bytes_at_commit.append(path.exists())
                committed.set()
            return result

        def observe_call(operation):
            nonlocal caller
            if isinstance(operation, blob_authority._ReclaimBlobs):
                caller = get_ident()
                wait = operation.unlinked.wait
                fence = operation.fence

                def observe_wait(timeout):
                    nonlocal timed_out
                    assert entered.wait(5)
                    assert not wait(timeout)
                    timed_out = True
                    return False

                class ObserveFence:
                    def __enter__(self):
                        if get_ident() == caller:
                            caller_at_fence.set()
                        return fence.__enter__()

                    def __exit__(self, *args):
                        return fence.__exit__(*args)

                operation.unlinked.wait = observe_wait
                operation.fence = ObserveFence()
            return call(operation)

        def trace(frame, event, _arg):
            nonlocal interrupted
            if event == "line" and timed_out and not interrupted and frame.f_code is authority.try_reclaim.__code__:
                assert not caller_at_fence.is_set()
                interrupted = True
                raise KeyboardInterrupt
            return trace

        def attempt_reclaim():
            sys.settrace(trace)
            try:
                runtime._retry_blob_reclaims()
            finally:
                sys.settrace(None)

        monkeypatch.setattr(blob_authority, "_RECLAIM_LIST_TIMEOUT", 1)
        monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 0.25)
        monkeypatch.setattr(Path, "unlink", pause_unlink)
        monkeypatch.setattr(store, "commit", observe_commit)
        monkeypatch.setattr(authority, "_call", observe_call)
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempt = pool.submit(attempt_reclaim)
            attempt.add_done_callback(lambda _: caller_at_fence.set())
            try:
                assert caller_at_fence.wait(5)
                assert interrupted and path.exists()
                apply = pool.submit(receiver.apply_remote, "tree", update, b"", source.node_id)
                if attempt.done():
                    assert committed.wait(5)
                assert not committed.is_set(), "remote catalog committed before the paused unlink"
            finally:
                release.set()
            with pytest.raises(KeyboardInterrupt):
                attempt.result(timeout=5)
            assert outcome_kind(apply.result(timeout=5)) == "accepted"
        assert bytes_at_commit == [False]
        assert facade.stat(other, "new.bin").content_state == "pending"


@pytest.mark.parametrize("failed_index", [0, 1])
def test_slow_unlink_failure_does_not_starve_its_neighbours(offline_runtime, monkeypatch, failed_index):
    runtime = offline_runtime
    space = create_listed_space(runtime, "cleanup")
    candidates = sorted(runtime.blobs.put(space, bytes([i]), reason="test") for i in range(failed_index + 2))
    runtime.blobs.queue_reclaims(space, tuple(candidates))
    failed, later = candidates[failed_index:]
    failed_path = runtime.blobs._path(failed)
    later_path = runtime.blobs._path(later)
    unlink = Path.unlink
    elapsed = 0.0
    failures = 0

    def fail_slowly(path, *args, **kwargs):
        nonlocal elapsed, failures
        if path == failed_path:
            failures += 1
            elapsed += 2.0
            raise PermissionError("unlink exceeded the reclamation window")
        return unlink(path, *args, **kwargs)

    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed)
    monkeypatch.setattr(reclaims, "_RECLAIM_DURABILITY_WAIT", 1)
    monkeypatch.setattr(blob_authority, "_RECLAIM_LIST_TIMEOUT", 1)
    with monkeypatch.context() as patch:
        patch.setattr(reclaims, "_RECLAIM_WINDOW", 1)
        for module in (reclaims, blob_authority, blobs):
            patch.setattr(module, "time", clock)
        patch.setattr(Path, "unlink", fail_slowly)
        runtime._retry_blob_reclaims()
        assert failures >= 1
        if failed_index == 0:
            assert failures == 1 and later_path.exists()
        else:
            assert not runtime.blobs._path(candidates[0]).exists()
        for _ in range(failed_index + 1):
            runtime._retry_blob_reclaims()
        assert failed_path.exists()
        assert not later_path.exists()
        assert pending_reclaims(runtime.blobs) == (failed,)
    reclaim_until(runtime, lambda: not failed_path.exists())
    assert pending_reclaims(runtime.blobs) == ()


def test_healthy_reclaim_queue_drains_multiple_pages_in_one_round(offline_runtime, monkeypatch):
    runtime = offline_runtime
    space = create_listed_space(runtime, "cleanup")
    candidates = tuple(runtime.blobs.put(space, bytes([i]), reason="test") for i in range(5))
    runtime.blobs.queue_reclaims(space, candidates)
    monkeypatch.setattr(reclaims, "_RECLAIM_BATCH", 2)
    monkeypatch.setattr(reclaims, "_RECLAIM_WINDOW", 1)
    monkeypatch.setattr(reclaims, "_RECLAIM_DURABILITY_WAIT", 1)
    monkeypatch.setattr(blob_authority, "_RECLAIM_LIST_TIMEOUT", 1)
    runtime._retry_blob_reclaims()
    assert not any(runtime.blobs._path(digest).exists() for digest in candidates)
    assert pending_reclaims(runtime.blobs) == ()


@pytest.mark.parametrize("running", [False, True], ids=["at-start", "while-running"])
def test_a_missing_spaces_directory_keeps_pending_blobs(peers, running):
    local = peers.add("local", OWNER)
    source = peers.add("source", OWNER)
    first = local.fs.create_space("first").space_id
    other = source.fs.create_space("other").space_id
    digest = local.fs.write_bytes(first, "local.bin", PAYLOAD).blob_hash
    source.fs.write_bytes(other, "shared.bin", PAYLOAD)
    _join(source, local, other)
    assert local.runtime.purge_space(first)["purged"]
    assert not local.runtime.blobs.references(other, digest)
    local.runtime.blobs.queue_reclaims(None, (digest,))
    root = local.spaces_root
    away, kept = root.with_name("spaces-away"), root.with_name("space-kept")
    local.close()
    if running:
        (root / other).rename(kept)
        (root / other).mkdir()
        (root / other / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
        local.reopen()
        assert other in local.fs._refused_spaces
        root.rename(away)
        local.runtime._maintain_spaces(0)
    else:
        root.rename(away)
        local.reopen()
    assert local.runtime.blobs.contains(digest)
    local.close()
    assert not root.exists() or not any(root.iterdir())
    if root.exists():
        root.rmdir()
    away.rename(root)
    if running:
        (root / other / "journal.sqlite3").unlink()
        (root / other).rmdir()
        kept.rename(root / other)
    mark = len(local.events.seen)
    runtime = local.reopen()
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
    if runtime.blobs.pending_reclaim_count():
        assert "orgfs.blob.reclaim-deferred" in local.events.names()[mark:]
        reclaim_until(runtime, lambda: runtime.blobs.pending_reclaim_count() == 0)
    assert local.fs.read_bytes(other, "shared.bin") == PAYLOAD
