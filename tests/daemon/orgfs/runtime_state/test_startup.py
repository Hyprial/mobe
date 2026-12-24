# Decisions:
# - Design §2.3 / §2.7 / §9 R6, C1 report §12: the startup scan opens v3
#   spaces, refuses an old (``journal.sqlite3``) or unknown/corrupt layout for
#   that space only with ``ORGFS_LAYOUT_UNSUPPORTED`` and its ``reason``,
#   never writes a refused directory, and deletes unfinished creations (no
#   ``space.json``, or v3 with no meta ``space`` root).
# - Crash recovery is exercised through the runtime: a commit that dies right
#   after ``batch.pending`` became durable is redone at the next start
#   (``orgfs.state.batch-recovered``); a torn ``batch.pending`` is discarded
#   (``orgfs.state.batch-discarded``); the space stays usable either way.
# - Package F6 (R3-8): a refused space keeps the store's explanation and
#   migration guide in its message, and an error re-raised through the space
#   command loop names its code once.
# - Package F7 (ruling 7): an error raised without an explanation shows only
#   its code, in ``message`` and in ``str()``; one with an explanation keeps
#   ``code: explanation``.
"""Startup scan and crash recovery of ``OrgFsRuntime``."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import base64
import binascii
import errno
import json
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import sys
from types import SimpleNamespace
import uuid

import pytest

from mobe.core.app.application.messaging.orgfs_bridge import _OrgFsBridgeMixin
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.state import MIGRATION_GUIDE, Batch, FileOps, FileStateStore
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import DELTA_MAGIC, encode_batch, encode_record
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import document_paths
from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.orgfs.contracts.support.network import FakeNetwork

from .support import Events, snapshot, text

UNSUPPORTED = ipc_errors.ORGFS_LAYOUT_UNSUPPORTED
REPAIR_GUIDANCE = (
    "repair the space directory in place, or put it back, and then restart the daemon; "
    "do not remove it unless this copy is no longer needed"
)


def _runtime(state_dir: Path, events: Events | None = None, *, author: str = "user:owner") -> OrgFsRuntime:
    return OrgFsRuntime(state_dir, node_id="node-a", author=author, logger=events, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))


def _space_dir(state_dir: Path, space_id: str) -> Path:
    return state_dir / "orgfs" / "spaces" / space_id


def _seed(state_dir: Path, *, author: str = "user:owner") -> str:
    runtime = _runtime(state_dir, author=author)
    try:
        space = runtime.facade.create_space("kept")
        runtime.facade.write_text(space.space_id, "a.md", "alpha")
        return space.space_id
    finally:
        runtime.close()


def _new_dir(root: Path) -> Path:
    path = root / str(uuid.uuid4())
    path.mkdir(parents=True)
    return path


def test_live_load_does_not_publish_a_refused_unfinished_join(tmp_path, monkeypatch):
    """A directory that could not be read at one start may hold data: it is kept until it is purged."""
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir, author="user:remote")
    path = _space_dir(state_dir, space_id)
    marker = path / "join.pending"
    marker.write_text(json.dumps({"spaceId": space_id}))
    scandir = os.scandir

    def fail_startup_scan(directory):
        if directory == path:
            raise OSError(errno.EIO, "injected directory read failure")
        return scandir(directory)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", fail_startup_scan)
        runtime = _runtime(state_dir)
    try:
        assert runtime.facade.has_refused_space(space_id)
        before = snapshot(path)
        with pytest.raises(OrgFsError) as failure:
            runtime.facade.load_space(space_id)
        assert (failure.value.code, failure.value.details["reason"]) == ("unavailable", "join-incomplete")
        assert runtime.facade.has_refused_space(space_id)
        assert runtime.facade.spaces() == ()
        assert space_id not in runtime.stores
        assert snapshot(path) == before
    finally:
        runtime.close()
    restarted = _runtime(state_dir)
    try:
        assert snapshot(path) == before
        assert restarted.facade.has_refused_space(space_id)
        assert restarted.purge_space(space_id)["purged"]
        assert not path.exists()
        assert not restarted.facade.has_refused_space(space_id)
    finally:
        restarted.close()


def test_live_load_preserves_a_refused_unfinished_join_with_local_writes(tmp_path, monkeypatch):
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    path = _space_dir(state_dir, space_id)
    marker = path / "join.pending"
    marker.write_text(json.dumps({"spaceId": space_id}))
    scandir = os.scandir

    def fail_startup_scan(directory):
        if directory == path:
            raise OSError(errno.EIO, "injected directory read failure")
        return scandir(directory)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", fail_startup_scan)
        runtime = _runtime(state_dir)
    try:
        assert runtime.facade.has_refused_space(space_id)
        before = snapshot(path)
        with pytest.raises(OrgFsError) as failure:
            runtime.facade.load_space(space_id)
        assert (failure.value.code, failure.value.details["reason"]) == ("unavailable", "join-incomplete")
        assert runtime.facade.has_refused_space(space_id)
        assert runtime.facade.spaces() == ()
        assert space_id not in runtime.stores
        assert snapshot(path) == before
    finally:
        runtime.close()
    restarted = _runtime(state_dir)
    try:
        assert restarted.facade.spaces() == ()
        assert restarted.facade.has_refused_space(space_id)
        assert marker.is_file()
        assert snapshot(path) == before
    finally:
        restarted.close()


def test_startup_opens_v3_refuses_other_layouts_per_space_and_discards_unfinished(tmp_path) -> None:
    state_dir = tmp_path / "node"
    kept = _seed(state_dir)
    root = state_dir / "orgfs" / "spaces"
    legacy = _new_dir(root)
    (legacy / "journal.sqlite3").write_bytes(b"SQLite format 3\x00" + bytes(range(64)))
    (legacy / "blobs").mkdir()
    (legacy / "blobs" / "kept.bin").write_bytes(b"legacy blob")
    unknown = _new_dir(root)
    (unknown / "space.json").write_text('{"layoutVersion": 2}')
    mismatch = _new_dir(root)
    (mismatch / "space.json").write_text(
        json.dumps({"layoutVersion": 3, "spaceId": str(uuid.uuid4()), "createdAt": "x"})
    )
    unfinished = _new_dir(root)
    (unfinished / "docs").mkdir()
    rootless = root / str(uuid.uuid4())
    FileStateStore.open(rootless, create=True).close()
    refused = {legacy: "legacy-journal", unknown: "unknown-space-json", mismatch: "space-id-mismatch"}
    before = {path: snapshot(path) for path in refused}
    events = Events()

    runtime = _runtime(state_dir, events)
    try:
        assert [info.space_id for info in runtime.facade.spaces()] == [kept]
        assert text(runtime.facade, kept, "a.md") == "alpha"
        runtime.facade.write_text(kept, "b.md", "beta")
        for path, reason in refused.items():
            with pytest.raises(OrgFsError) as error:
                runtime.facade.stat(path.name, "id:root")
            assert error.value.code == UNSUPPORTED
            assert error.value.details["reason"] == reason
            with pytest.raises((OrgFsError, StoreError)) as again:
                runtime.facade.create_space("taken", space_id=path.name)
            assert again.value.code == UNSUPPORTED
        assert not unfinished.exists()
        assert not rootless.exists()
        assert events.names().count("orgfs.space.layout-unsupported") == 3
        assert events.names().count("orgfs.space.unfinished-discarded") == 2
    finally:
        runtime.close()
    for path in refused:
        assert snapshot(path) == before[path]


@pytest.mark.parametrize(
    "fault", ["mode-0300", "space.json", "batch.pending", "open-fsync", "meta.delta", "scandir"],
)
def test_startup_leaves_an_unreadable_space_unavailable_until_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    if fault == "mode-0300" and (sys.platform == "win32" or os.geteuid() == 0):
        pytest.skip("requires POSIX permissions enforced for the current user")
    state_dir = tmp_path / "node"
    healthy = _seed(state_dir)
    seed = _runtime(state_dir)
    try:
        damaged = seed.facade.create_space("damaged").space_id
        seed.facade.write_text(damaged, "kept.md", "keep me")
    finally:
        seed.close()
    space_dir = _space_dir(state_dir, damaged)
    if fault in {"mode-0300", "batch.pending", "open-fsync"}:
        (space_dir / "batch.pending.tmp").write_bytes(b"unpublished data")
    if fault == "batch.pending":
        (space_dir / "batch.pending").write_bytes(b"torn batch")
    before = snapshot(space_dir)
    if fault not in {"mode-0300", "open-fsync", "scandir"}:
        assert fault in before
    read_bytes = Path.read_bytes
    fsync_dir = FileOps.fsync_dir
    scandir = os.scandir

    def scandir_with_fault(path):
        if path == space_dir:
            raise OSError(errno.EIO, "injected space listing failure", path)
        return scandir(path)

    def read_with_fault(path: Path) -> bytes:
        if path == space_dir / fault:
            raise OSError(errno.EIO, "injected space read failure", path)
        return read_bytes(path)

    def fsync_with_fault(ops: FileOps, path: Path, step: str) -> None:
        if path == space_dir:
            raise OSError(errno.EIO, "injected space directory fsync failure", path)
        fsync_dir(ops, path, step)

    events = Events()
    mode = space_dir.stat().st_mode & 0o777
    try:
        with monkeypatch.context() as patch:
            if fault == "mode-0300":
                space_dir.chmod(0o300)
            elif fault == "open-fsync":
                patch.setattr(FileOps, "fsync_dir", fsync_with_fault)
            elif fault == "scandir":
                patch.setattr(os, "scandir", scandir_with_fault)
            else:
                patch.setattr(Path, "read_bytes", read_with_fault)
            runtime = _runtime(state_dir, events)
    finally:
        space_dir.chmod(mode)

    try:
        facade = runtime.facade
        assert [info.space_id for info in facade.spaces()] == [healthy]
        assert set(facade._refused_spaces) == {damaged}
        assert facade.has_refused_space(damaged)
        assert facade.has_refused_space()
        assert damaged not in runtime.stores
        assert text(facade, healthy, "a.md") == "alpha"
        facade.write_text(healthy, "b.md", "beta")
        assert text(facade, healthy, "b.md") == "beta"
        assert any(
            event == "orgfs.space.unavailable" and fields["spaceId"] == damaged
            for event, fields in events.seen
        )
        for operation, args in (
            (facade.read_text, (damaged, "kept.md")),
            (facade.write_text, (damaged, "kept.md", "overwritten")),
            (runtime.status, (damaged,)),
            (runtime.watch_events, (damaged, "*", None)),
            (facade.read_admission_snapshot, (damaged,)),
            (runtime.join, (damaged,)),
            (runtime.checkout, (damaged, True)),
            (runtime.purge_space, (damaged,)),
        ):
            with pytest.raises(OrgFsError) as error:
                operation(*args)
            assert error.value.code == "unavailable"
            assert error.value.details["spaceId"] == damaged
        with pytest.raises(OrgFsError) as create_error:
            facade.create_space("replacement", space_id=damaged)
        assert create_error.value.code == "unavailable"
        assert create_error.value.details["spaceId"] == damaged

        network = FakeNetwork()
        advertised = []
        announce = KeySpace().orgfs_announce(runtime.node_id)
        registration = network.add_node("observer").subscribe(
            announce, lambda sample: advertised.append(json.loads(sample.payload)),
        )
        try:
            runtime.bind_transport(network.add_node(runtime.node_id))
            assert runtime._announce_all()
            assert [item["spaceId"] for item in advertised[-1]["spaces"]] == [healthy]
        finally:
            registration.close()
    finally:
        runtime.close()
    assert snapshot(space_dir) == before

    restarted = _runtime(state_dir)
    try:
        assert text(restarted.facade, damaged, "kept.md") == "keep me"
        restarted.facade.write_text(damaged, "kept.md", "repaired")
        assert text(restarted.facade, damaged, "kept.md") == "repaired"
    finally:
        restarted.close()


@pytest.mark.parametrize("document", ["meta", "tree"])
@pytest.mark.parametrize("record", ["single", "merged", "with-temp", "pending"])
def test_startup_refuses_only_a_space_with_an_undecodable_directory_update(tmp_path, document, record):
    state_dir = tmp_path / "node"
    healthy = _seed(state_dir)
    damaged = _seed(state_dir)
    space_dir = _space_dir(state_dir, damaged)
    delta = space_dir / f"{document}.delta"
    original = delta.read_bytes()
    pending = space_dir / "batch.pending"
    if record == "pending":
        pending.write_bytes(encode_batch(Batch(appends=((document, b"\xff"),))))
    else:
        delta.write_bytes((DELTA_MAGIC if record == "single" else original) + encode_record(b"\xff"))
    if record in {"with-temp", "pending"}:
        (space_dir / "batch.pending.tmp").write_bytes(b"unpublished data")
    before = snapshot(space_dir)
    events = Events()

    runtime = _runtime(state_dir, events)
    try:
        assert set(runtime.facade._refused_spaces) == {damaged}
        assert runtime.facade.has_refused_space(damaged)
        assert runtime.facade.has_refused_space()
        assert damaged not in runtime.stores
        assert [space.space_id for space in runtime.facade.spaces()] == [healthy]
        assert text(runtime.facade, healthy, "a.md") == "alpha"
        with pytest.raises(OrgFsError) as error:
            runtime.facade.space_meta(damaged)
        assert error.value.code == "unavailable"
        assert error.value.details["spaceId"] == damaged
        assert error.value.details["reason"] == "undecodable-update"
        assert str(space_dir) not in str(error.value)
        assert any(
            name == "orgfs.space.unavailable" and fields.get("reason") == "undecodable-update"
            for name, fields in events.seen
        )
        with pytest.raises(OrgFsError) as refused:
            runtime.facade.create_space("replacement", space_id=damaged)
        assert refused.value.code == "unavailable"
        assert snapshot(space_dir) == before
    finally:
        runtime.close()

    delta.write_bytes(original)
    pending.unlink(missing_ok=True)
    restarted = _runtime(state_dir)
    try:
        assert text(restarted.facade, damaged, "a.md") == "alpha"
    finally:
        restarted.close()


@pytest.mark.parametrize("record", ["pending-single", "merged"])
def test_pending_batch_with_one_bad_content_update_does_not_refuse_the_space(tmp_path, record):
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    runtime = _runtime(state_dir)
    try:
        runtime.facade.write_text(space_id, "bad.md", "original content")
        doc_id = runtime.facade.stat(space_id, "bad.md").doc_id
        assert doc_id is not None
    finally:
        runtime.close()
    space_dir = _space_dir(state_dir, space_id)
    state, delta = document_paths(space_dir, doc_id)
    pending = space_dir / "batch.pending"
    if record == "pending-single":
        state.unlink(missing_ok=True)
        delta.unlink()
        pending.write_bytes(encode_batch(Batch(appends=((doc_id, b"\xff"),))))
    else:
        delta.write_bytes(delta.read_bytes() + encode_record(b"\xff"))

    runtime = _runtime(state_dir)
    try:
        assert [space.space_id for space in runtime.facade.spaces()] == [space_id]
        assert text(runtime.facade, space_id, "a.md") == "alpha"
        assert not pending.exists()
        assert runtime.stores.get(space_id).recovered_batch is (record == "pending-single")
        with pytest.raises(ValueError):
            runtime.facade.read_text(space_id, "bad.md")
        bridge = SimpleNamespace(_require_orgfs_runtime=lambda: runtime)
        params = {"spaceId": space_id, "path": "bad.md"}
        for method, extra in (("orgfs.read", {}), ("orgfs.write", {"text": "replacement"})):
            with pytest.raises(DaemonRequestError) as error:
                _OrgFsBridgeMixin.dispatch_orgfs(bridge, method, {**params, **extra})
            assert error.value.code == ipc_errors.INVALID_ARGUMENT
    finally:
        runtime.close()


@pytest.mark.parametrize("fault", [
    "ETIMEDOUT", "ENOTDIR", "EINTR", "meta.delta", "tree.delta", "meta.state", "batch.pending", "admission.json",
])
def test_startup_refuses_only_the_space_with_an_io_subclass_error(tmp_path, monkeypatch, fault):
    state_dir = tmp_path / "node"
    healthy, damaged = _seed(state_dir), _seed(state_dir)
    directory = _space_dir(state_dir, damaged)
    with monkeypatch.context() as patch:
        if fault.isupper():
            read_bytes = Path.read_bytes

            def fail_read(path):
                if path == directory / "meta.delta":
                    raise OSError(getattr(errno, fault), "injected read failure")
                return read_bytes(path)

            patch.setattr(Path, "read_bytes", fail_read)
        else:
            target = directory / fault
            target.unlink(missing_ok=True)
            target.mkdir()
        runtime = _runtime(state_dir)
    try:
        assert set(runtime.facade._refused_spaces) == {damaged}
        assert runtime.facade.has_refused_space(damaged)
        assert damaged not in runtime.stores
        assert text(runtime.facade, healthy, "a.md") == "alpha"
        with pytest.raises(OrgFsError) as refused:
            runtime.facade.space_meta(damaged)
        assert refused.value.code == "unavailable"
        assert refused.value.details["spaceId"] == damaged
    finally:
        runtime.close()


@pytest.mark.parametrize("raw", [b"\x00" * 32, b'{"schema":', b'[]', b'{"schema":1,"snapshot":{},"digest":""}'])
def test_startup_refuses_only_the_space_with_a_damaged_admission_record(tmp_path, raw):
    state_dir = tmp_path / "node"
    healthy, damaged = _seed(state_dir), _seed(state_dir)
    directory = _space_dir(state_dir, damaged)
    (directory / "admission.json").write_bytes(raw)
    before = snapshot(directory)
    runtime = _runtime(state_dir)
    try:
        assert set(runtime.facade._refused_spaces) == {damaged}
        assert damaged not in runtime.stores
        assert text(runtime.facade, healthy, "a.md") == "alpha"
        with pytest.raises(OrgFsError) as refused:
            runtime.facade.space_meta(damaged)
        assert refused.value.code == "unavailable"
        assert refused.value.details["spaceId"] == damaged
        assert refused.value.details["reason"] == "invalid-admission-record"
        assert refused.value.message == f"cannot decode the local admission record; {REPAIR_GUIDANCE}"
        assert snapshot(directory) == before
    finally:
        runtime.close()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires POSIX directory permission checks")
def test_a_space_without_directory_permissions_advises_repair_before_restart(tmp_path):
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    path = _space_dir(state_dir, space_id)
    before = snapshot(path)
    mode = path.stat().st_mode
    path.chmod(0)
    try:
        runtime = _runtime(state_dir)
        try:
            with pytest.raises(OrgFsError) as refused:
                runtime.facade.space_meta(space_id)
            assert refused.value.code == "unavailable"
            assert refused.value.message == f"space storage could not be opened during startup; {REPAIR_GUIDANCE}"
        finally:
            runtime.close()
    finally:
        path.chmod(mode)
    assert snapshot(path) == before


@pytest.mark.parametrize("filename", ["meta.delta", "tree.delta", "meta.state"])
def test_create_with_a_refused_id_preserves_corrupt_space_files(tmp_path, filename):
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    directory = _space_dir(state_dir, space_id)
    (directory / filename).write_bytes(b"foreign storage header")
    before = snapshot(directory)
    runtime = _runtime(state_dir)
    try:
        assert runtime.facade.has_refused_space(space_id)
        with pytest.raises(OrgFsError) as refused:
            runtime.facade.create_space("replacement", space_id=space_id)
        assert refused.value.code == UNSUPPORTED
        assert refused.value.details["reason"] == "corrupt-file"
        assert snapshot(directory) == before
    finally:
        runtime.close()


def test_startup_propagates_a_value_error_from_directory_installation(tmp_path, monkeypatch):
    state_dir = tmp_path / "node"
    _seed(state_dir)

    def fail_install(*_args):
        raise ValueError("injected directory installation bug")

    monkeypatch.setattr(DocRegistry, "_install_meta", fail_install)
    with pytest.raises(ValueError, match="injected directory installation bug"):
        runtime = _runtime(state_dir)
        runtime.close()


def test_an_unstatable_non_uuid_entry_still_refuses_startup(tmp_path, monkeypatch):
    state_dir = tmp_path / "node"
    _seed(state_dir)
    entry = state_dir / "orgfs" / "spaces" / "not-a-uuid"
    entry.mkdir()
    lstat = Path.lstat

    def fail_entry(path, *args, **kwargs):
        if path == entry:
            raise OSError(errno.EIO, "injected entry stat failure", path)
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", fail_entry)
        with pytest.raises(OSError, match="injected entry stat failure"):
            runtime = _runtime(state_dir)
            runtime.close()


def test_member_departure_preserves_a_refused_replica(tmp_path, monkeypatch):
    state_dir = tmp_path / "node"
    damaged = _seed(state_dir)
    space_dir = _space_dir(state_dir, damaged)
    before = snapshot(space_dir)
    read_bytes = Path.read_bytes

    def fail_meta(path):
        if path == space_dir / "meta.delta":
            raise OSError(errno.EIO, "injected meta read failure", path)
        return read_bytes(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fail_meta)
        runtime = _runtime(state_dir)
    try:
        intent = state_dir / "orgfs" / "member-departures" / f"{damaged}.json"
        with pytest.raises(OrgFsError) as error:
            runtime._finish_member_departure(
                intent, {"org": "group-test", "directory": damaged, "acl": str(uuid.uuid4()), "owner": "user:other"},
            )
        assert error.value.code == "unavailable"
        assert error.value.details["spaceId"] == damaged
        assert not intent.exists()
        assert snapshot(space_dir) == before
    finally:
        runtime.close()


@pytest.mark.parametrize("reason", ["legacy-journal", "unknown-space-json", "space-id-mismatch", "corrupt-file"])
def test_refusal_query_distinguishes_old_layout_from_possible_current_data(tmp_path, reason):
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    space = _space_dir(state_dir, space_id)
    if reason == "legacy-journal":
        (space / "space.json").unlink()
        (space / "journal.sqlite3").write_bytes(b"SQLite format 3\x00")
    elif reason == "unknown-space-json":
        (space / "space.json").write_text('{"layoutVersion": 2}')
    elif reason == "space-id-mismatch":
        (space / "space.json").write_text(json.dumps({"layoutVersion": 3, "spaceId": str(uuid.uuid4())}))
    else:
        (space / "meta.delta").write_bytes(b"foreign delta header")

    runtime = _runtime(state_dir)
    try:
        facade = runtime.facade
        assert set(facade._refused_spaces) == {space_id}
        assert facade.has_refused_space(space_id)
        assert not facade.has_refused_space(str(uuid.uuid4()))
        assert facade.has_refused_space() is (reason != "legacy-journal")
        with pytest.raises(OrgFsError) as error:
            facade.space_meta(space_id)
        assert error.value.details["reason"] == reason
    finally:
        runtime.close()


def test_refusal_query_exempts_the_legacy_tree_checkpoint_reason(tmp_path):
    runtime = _runtime(tmp_path / "node")
    try:
        facade = runtime.facade
        checkpoint = str(uuid.uuid4())
        facade.refuse_space(checkpoint, UNSUPPORTED, {"reason": "legacy-tree-checkpoint"})
        assert facade.has_refused_space(checkpoint)
        assert not facade.has_refused_space()
        facade.refuse_space(str(uuid.uuid4()), UNSUPPORTED, {"reason": "legacy-tree"})
        assert facade.has_refused_space()
    finally:
        runtime.close()


def test_a_refused_space_and_a_failed_command_name_their_code_once_and_keep_the_reason(tmp_path) -> None:
    state_dir = tmp_path / "node"
    kept = _seed(state_dir)
    legacy = _new_dir(state_dir / "orgfs" / "spaces")
    (legacy / "journal.sqlite3").write_bytes(b"SQLite format 3\x00" + bytes(range(64)))

    runtime = _runtime(state_dir)
    try:
        runtime.facade._raise_space_refusal(legacy.name, code="unavailable")
        with pytest.raises(OrgFsError) as refused:
            runtime.facade.stat(legacy.name, "id:root")
        with pytest.raises(OrgFsError) as failed:
            runtime.facade.write_text(kept, "missing-dir/a.md", "alpha")
    finally:
        runtime.close()

    assert refused.value.code == UNSUPPORTED
    assert str(refused.value).count(UNSUPPORTED) == 1
    assert refused.value.message.endswith(f"see {MIGRATION_GUIDE}; restart the daemon after migration")
    assert "remov" not in refused.value.message
    assert "legacy-journal" in refused.value.message
    assert refused.value.details["guide"] == MIGRATION_GUIDE
    code = failed.value.code
    assert str(failed.value).count(code) == 1
    assert not failed.value.message.startswith(f"{code}: ")


def test_an_error_without_an_explanation_shows_only_its_code(tmp_path) -> None:
    state_dir = tmp_path / "node"
    kept = _seed(state_dir)
    runtime = _runtime(state_dir)
    try:
        with pytest.raises(OrgFsError) as missing_space:
            runtime.facade.stat("missing-space", "id:root")
        with pytest.raises(OrgFsError) as missing_doc:
            runtime.facade.read_text(kept, "id:not-a-node")
    finally:
        runtime.close()

    for raised in (missing_space.value, missing_doc.value):
        assert raised.message == raised.code
        assert str(raised) == raised.code
    assert str(OrgFsError("unknown-doc")) == "unknown-doc"
    assert str(OrgFsError("unknown-doc", {"message": "unknown-doc"})) == "unknown-doc"
    assert str(OrgFsError("unknown-doc", {"message": "gone"})) == "unknown-doc: gone"
    assert str(StoreError("unknown-doc")) == "unknown-doc"
    assert str(StoreError("unknown-doc", "gone")) == "unknown-doc: gone"


def test_a_directory_not_named_by_a_uuid_refuses_startup(tmp_path) -> None:
    state_dir = tmp_path / "node"
    (state_dir / "orgfs" / "spaces" / "not-a-space").mkdir(parents=True)

    with pytest.raises(StoreError) as error:
        _runtime(state_dir)

    assert error.value.code == ipc_errors.ORGFS_INVALID_SPACE_DIRECTORY


def test_an_unreadable_spaces_root_still_refuses_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    root = _space_dir(state_dir, space_id).parent
    iterdir = Path.iterdir

    def iterdir_with_fault(path: Path):
        if path == root:
            raise OSError(errno.EIO, "injected spaces root read failure", path)
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir_with_fault)
    with pytest.raises(OSError, match="injected spaces root read failure"):
        _runtime(state_dir)


def test_an_unreadable_shared_blob_database_still_refuses_startup(tmp_path: Path) -> None:
    state_dir = tmp_path / "node"
    _seed(state_dir)
    (state_dir / "orgfs" / "blob-refs.sqlite3").write_bytes(b"unreadable shared database")
    hosts = standalone_actor_host_registry()
    try:
        with pytest.raises(sqlite3.DatabaseError):
            OrgFsRuntime(state_dir, node_id="node-a", author="user:owner", actor_host=hosts.host_for("orgfs"))
    finally:
        assert hosts.shutdown()


def test_a_commit_that_died_after_its_batch_became_durable_is_redone_at_start(tmp_path) -> None:
    state_dir = tmp_path / "node"
    runtime = _runtime(state_dir)
    space_id = runtime.facade.create_space("kept").space_id
    runtime.facade.write_text(space_id, "a.md", "alpha")
    store = runtime.stores.get(space_id)
    assert store is not None

    crashed = tmp_path / "crashed"
    apply = store._apply  # noqa: SLF001 - the crash point under test

    def copy_then_apply(batch: object) -> None:
        shutil.copytree(state_dir, crashed)
        apply(batch)

    store._apply = copy_then_apply  # noqa: SLF001
    runtime.facade.write_text(space_id, "b.md", "beta")
    runtime.close()
    state_dir = crashed
    assert (_space_dir(state_dir, space_id) / "batch.pending").exists()

    events = Events()
    runtime = _runtime(state_dir, events)
    try:
        assert "orgfs.state.batch-recovered" in events.names()
        assert not (_space_dir(state_dir, space_id) / "batch.pending").exists()
        assert text(runtime.facade, space_id, "a.md") == "alpha"
        assert text(runtime.facade, space_id, "b.md") == "beta"
        runtime.facade.write_text(space_id, "c.md", "gamma")
        assert text(runtime.facade, space_id, "c.md") == "gamma"
    finally:
        runtime.close()


def test_a_torn_batch_is_discarded_at_start_and_the_space_stays_usable(tmp_path) -> None:
    state_dir = tmp_path / "node"
    space_id = _seed(state_dir)
    body = json.dumps(
        {"appends": [["tree", base64.b64encode(b"\x00\x00").decode()]], "deletes": []}
    ).encode()
    crc = (binascii.crc32(body) & 0xFFFFFFFF) ^ 1
    pending = _space_dir(state_dir, space_id) / "batch.pending"
    pending.write_bytes(b"ORGFSBT3" + struct.pack(">II", len(body), crc) + body)
    events = Events()

    runtime = _runtime(state_dir, events)
    try:
        assert "orgfs.state.batch-discarded" in events.names()
        assert not pending.exists()
        assert text(runtime.facade, space_id, "a.md") == "alpha"
        runtime.facade.write_text(space_id, "a.md", "alpha 2")
        assert text(runtime.facade, space_id, "a.md") == "alpha 2"
    finally:
        runtime.close()
