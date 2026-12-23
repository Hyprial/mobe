"""Explicit-ID creation cannot recover a space barred by local lifecycle state."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from uuid import uuid4

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import OrgFsRuntime
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import StateTree
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch, FileStateStore
from mobe.identity import ORG_META_DOC
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime

from .support import space_path


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("phase", ["prepared", "detached"])
def test_create_refuses_pending_purge(tmp_path, runtime, monkeypatch, phase, restart):
    sid = str(uuid4())
    home = tmp_path / "node"
    node = runtime(home)
    original = node.facade.create_space("space", space_id=sid)
    node._write_space_purge_intent(sid, phase)
    if phase == "detached":
        node._purging_spaces.add(sid)
        assert node.facade.detach_space(sid)

    def preserve_intent(_self, _space_id, _intent):
        raise OSError("purge cannot finish yet")

    if restart:
        node.close()
        monkeypatch.setattr(OrgFsRuntime, "_finish_space_purge", preserve_intent)
        node = runtime(home)

    path = space_path(home, sid)
    original_meta = (path / "meta.delta").read_bytes()
    intent = node._intent_path(sid)
    original_intent = intent.read_bytes()
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space("space", space_id=sid)
    assert refused.value.code == "unavailable"
    assert (path / "meta.delta").read_bytes() == original_meta
    assert intent.read_bytes() == original_intent
    if node.facade.spaces():
        assert node.facade.spaces() == (original,)


@pytest.mark.parametrize("restart", [False, True])
def test_create_refuses_completed_local_departure(tmp_path, runtime, restart):
    sid, acl = str(uuid4()), str(uuid4())
    home = tmp_path / "node"
    node = runtime(home)
    org = f"group-{sid}"
    original = node.facade.create_space(org, space_id=sid)
    receipt = node._member_departure_path(sid)
    receipt.parent.mkdir()
    receipt.write_text(json.dumps({
        "org": org, "directory": sid, "acl": acl, "complete": True,
        "owner": "user:previous-owner", "operationId": "leave-test",
    }), encoding="utf-8")
    if restart:
        node.close()
        node = runtime(home)
    target = space_path(home, sid)
    original_meta = (target / "meta.delta").read_bytes()
    original_receipt = receipt.read_bytes()
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space(org, space_id=sid)
    assert refused.value.code == "unknown-space"
    assert node.facade.spaces() == (original,)
    assert (target / "meta.delta").read_bytes() == original_meta
    assert receipt.read_bytes() == original_receipt


@pytest.mark.parametrize("restart", [False, True])
def test_create_refuses_deleted_organization_record(tmp_path, runtime, restart):
    sid = str(uuid4())
    home = tmp_path / "node"
    node = runtime(home)
    org = f"group-{sid}"
    original = node.facade.create_space(org, space_id=sid)
    node._record_deleted_org(org)
    if restart:
        node.close()
        node = runtime(home)
    target = space_path(home, sid)
    original_meta = (target / "meta.delta").read_bytes()
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space("other", space_id=sid)
    assert refused.value.code == "ORG_ALREADY_DELETED"
    assert node.facade.spaces() == (original,)
    assert node._deleted_org_state(org) == "deleted"
    assert (target / "meta.delta").read_bytes() == original_meta


@pytest.mark.parametrize("restart", [False, True])
def test_create_refuses_deleted_organization_metadata(tmp_path, own_daemon_application, restart):
    sid = str(uuid4())
    home = tmp_path / "node"

    def open_app():
        return own_daemon_application(DaemonApplication(
            state_dir=home / "state", socket_path=home / "daemon.sock",
            mobe_home=home, node_id="node-test", owner="test-owner", **daemon_dependencies(),
        ))

    app = open_app()
    node = app._require_orgfs_runtime()
    org = f"group-{sid}"
    original = node.facade.create_space(org, space_id=sid)
    node.facade.mkdir(sid, "directory")
    node.facade.write_text(sid, ORG_META_DOC, json.dumps({"state": "deleted"}))
    if restart:
        app._close()
        app._close_home_lease()
        app = open_app()
        node = app._require_orgfs_runtime()
    target = space_path(app.state_dir, sid)
    before = {file.name: file.read_bytes() for file in target.iterdir() if file.is_file()}
    assert node._deleted_org_state(org) is None
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space(org, space_id=sid)
    assert refused.value.code == "ORG_ALREADY_DELETED"
    assert node.facade.spaces() == (original,)
    assert {file.name: file.read_bytes() for file in target.iterdir() if file.is_file()} == before


@pytest.mark.parametrize("restart", [False, True])
def test_deleted_organization_is_purged_directory_first_then_acl(tmp_path, own_daemon_application, restart):
    directory, acl = str(uuid4()), str(uuid4())
    home = tmp_path / "node"

    def open_app():
        return own_daemon_application(DaemonApplication(
            state_dir=home / "state", socket_path=home / "daemon.sock",
            mobe_home=home, node_id="node-test", owner="test-owner", **daemon_dependencies(),
        ))

    app = open_app()
    node = app._require_orgfs_runtime()
    org = f"group-{directory}"
    node.facade.create_space(org, space_id=directory)
    node.facade.create_space(f"{org}-acl", space_id=acl)
    node.facade.update_space_meta(directory, {"aclSpaceId": acl})
    node.facade.mkdir(directory, "directory")
    node.facade.write_text(directory, ORG_META_DOC, json.dumps({"state": "deleted"}))
    assert node.purge_space(directory)["purged"]
    if restart:
        app._close()
        app._close_home_lease()
        app = open_app()
        node = app._require_orgfs_runtime()
    assert node.purge_space(acl)["purged"]
    assert node.facade.spaces() == ()
    assert not space_path(app.state_dir, directory).exists()
    assert not space_path(app.state_dir, acl).exists()


def test_create_without_org_policy_does_not_interpret_document(tmp_path, runtime):
    node = runtime(tmp_path / "node")
    sid = str(uuid4())
    org = f"group-{sid}"
    original = node.facade.create_space(org, space_id=sid)
    node.facade.mkdir(sid, "directory")
    node.facade.write_text(sid, ORG_META_DOC, json.dumps({"state": "deleted"}))
    assert node.facade.create_space(org, space_id=sid) == original


@pytest.mark.parametrize("restart", [False, True])
def test_create_refuses_a_stored_root_tombstone(tmp_path, runtime, restart):
    sid = str(uuid4())
    initial_home = tmp_path / "written"
    node = runtime(initial_home)
    original = node.facade.create_space("space", space_id=sid)
    node.close()
    target = space_path(initial_home, sid)
    store = FileStateStore.open(target)
    try:
        tree = StateTree(client_id=1, update=store.load("tree"))
        before = tree.doc.get_state()
        root = tree.row("root")
        assert root is not None
        tree._write_node({**root, "deleted": True})
        store.commit(Batch(appends=(("tree", tree.doc.get_update(before)),)))
    finally:
        store.close()
    before = (target / "tree.delta").read_bytes()
    if restart:
        node = runtime(initial_home)
    else:
        home = tmp_path / "retry"
        node = runtime(home)
        destination = space_path(home, sid)
        destination.parent.mkdir(parents=True, exist_ok=True)
        target.rename(destination)
        target = destination
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space("space", space_id=sid)
    assert refused.value.code == "unknown-space"
    assert node.facade.spaces() == ((original,) if restart else ())
    assert (target / "tree.delta").read_bytes() == before


def test_explicit_create_takes_space_lock_before_directory_lock(tmp_path, runtime, monkeypatch):
    sid = str(uuid4())
    facade = runtime(tmp_path).facade
    space_lock = facade._space_lock(sid)
    get_lock = facade._space_lock
    reached = Event()

    def observed_lock(space_id):
        if space_id == sid:
            reached.set()
        return get_lock(space_id)

    monkeypatch.setattr(facade, "_space_lock", observed_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with space_lock:
            work = pool.submit(facade.create_space, "first", space_id=sid)
            assert reached.wait(5), "explicit create did not acquire the addressed space lock"
            acquired = facade._lock.acquire(timeout=2)
            if acquired:
                facade._lock.release()
            assert acquired, "explicit create held the directory lock while waiting for the space lock"
        assert work.result(timeout=5).space_id == sid


@pytest.mark.parametrize("guard", ["join.pending", "symlink", "_beginning_joins"])
def test_explicit_create_keeps_unregistered_store_fenced(tmp_path, runtime, guard):
    sid = str(uuid4())
    home = tmp_path / "source"
    source = runtime(home)
    source.facade.create_space("first", space_id=sid)
    source.close()
    before = space_path(home, sid)
    retry_home = tmp_path / "retry"
    retry = runtime(retry_home)
    target = space_path(retry_home, sid)
    target.parent.mkdir(parents=True, exist_ok=True)
    if guard == "join.pending":
        (before / guard).write_text("{}")
    if guard == "symlink":
        target.symlink_to(before, target_is_directory=True)
    else:
        before.rename(target)
        before = target
    if guard == "_beginning_joins":
        retry.facade._beginning_joins.add(sid)
    meta = (before / "meta.delta").read_bytes()
    with pytest.raises(OrgFsError) as refused:
        retry.facade.create_space("first", space_id=sid)
    assert refused.value.code == {
        "join.pending": "unavailable", "symlink": "unsafe-space-path", "_beginning_joins": "already-exists",
    }[guard]
    assert retry.facade.spaces() == ()
    assert (before / "meta.delta").read_bytes() == meta


@pytest.mark.parametrize("guard", ["_purging_spaces", "_excluded_orgs", "_joining"])
def test_explicit_create_checks_live_fences_without_durable_records(tmp_path, runtime, guard):
    sid = str(uuid4())
    org = f"group-{sid}"
    node = runtime(tmp_path)
    original = node.facade.create_space(org, space_id=sid)
    assert not node._intent_path(sid).exists()
    assert not node._member_departure_path(sid).exists()
    if guard == "_purging_spaces":
        node._purging_spaces.add(sid)
    elif guard == "_excluded_orgs":
        node._excluded_orgs = lambda: frozenset({org})
    else:
        node.facade._joining.add(sid)
    with pytest.raises(OrgFsError) as refused:
        node.facade.create_space(org, space_id=sid)
    assert refused.value.code == {
        "_purging_spaces": "unavailable", "_excluded_orgs": "unknown-space", "_joining": "already-exists",
    }[guard]
    assert node.facade._existing_space(sid).info == original
