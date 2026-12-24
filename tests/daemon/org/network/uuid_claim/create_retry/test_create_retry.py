"""Organization creation must recover the same local directory identity."""

import json
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.composition.actors import ActorHostRegistry
from mobe.core.domain.cells.kinds.org.network.create.claim import run_org_create
from mobe.core.domain.cells.kinds.org.network.create.handler import claim_and_create_default_org, ipc_org_create
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceQuarantine, OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.ipc import publish_self_for_app
from mobe.core.domain.cells.kinds.org.network.state import add_left_org, org_create_intent
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import spaces
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError
from tests.daemon.org.network.uuid_claim.support import FakeOrgRegistryBackend, IsolatedOrgApp
from tests.daemon.orgfs.create_retry.support import FIRST, SECOND, fail_create_and_cleanup, space_path
from tests.support.org_keys.service import make_org_network_service


@pytest.mark.parametrize("default", [False, True])
def test_same_process_org_create_retry(tmp_path, monkeypatch, default):
    sid = str(uuid4())
    org = f"group-{sid}"
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-test", registry_claim=registry)

    def create():
        if default:
            return claim_and_create_default_org(app, "Original").created
        return ipc_org_create(app, {"name": "Original", "spaceId": sid})

    try:
        with monkeypatch.context() as fault:
            fault.setattr(spaces, "timestamp", lambda: FIRST)
            fired = fail_create_and_cleanup(fault, space_path(app.state_dir, sid))
            if default:
                fault.setattr(
                    "mobe.core.domain.cells.kinds.org.network.create.handler.uuid", SimpleNamespace(uuid4=lambda: sid),
                )
            with pytest.raises(DaemonRequestError) as first:
                create()
        assert first.value.code == "SUBMIT_OUTCOME_UNKNOWN"
        assert fired["delta.write"] >= 2 and fired["discard.rename"] == 1
        assert app.space_ids() == set()
        assert org_create_intent(app.mobe_home, org)["directorySpaceId"] == sid

        monkeypatch.setattr(spaces, "timestamp", lambda: SECOND)
        result = create()
        assert result["spaceId"] == sid
        assert result["space"]["createdAt"] == FIRST
        assert result["name"] == "Original"
        assert {sid, result["aclSpaceId"]} == app.space_ids()
        assert sid in app.tailnet_ids()
        assert org_create_intent(app.mobe_home, org) is None
    finally:
        app.close()


def test_org_create_cannot_claim_a_request_owner(tmp_path):
    sid = str(uuid4())
    org = f"group-{sid}"
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-test", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as refusal:
            ipc_org_create(app, {"name": "Original", "spaceId": sid, "owner": "user:other"})
        assert refusal.value.code == "INVALID_ARGUMENT"
        assert not registry.calls
        assert not app.space_ids()
        assert org_create_intent(app.mobe_home, org) is None
    finally:
        app.close()


@pytest.mark.parametrize("state", ["deleted", "left"])
@pytest.mark.parametrize("restart", [False, True])
def test_org_create_refuses_inactive_directory(tmp_path, restart, state):
    sid = str(uuid4())
    org = f"group-{sid}"
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-test", registry_claim=registry)
    try:
        fs = app._runtime.facade
        fs.create_space(org, space_id=sid)
        fs.mkdir(sid, "directory")
        fs.write_text(sid, ORG_META_DOC, json.dumps({"state": "deleted" if state == "deleted" else "creating"}))
        if state == "left":
            add_left_org(app.mobe_home, org)
        if restart:
            app.close()
            app = IsolatedOrgApp(tmp_path, node_id="node-test", registry_claim=registry)
        before = app._runtime.facade.read_text(sid, ORG_META_DOC)
        with pytest.raises(DaemonRequestError) as refusal:
            ipc_org_create(app, {"name": "Original", "spaceId": sid})
        assert refusal.value.code == ("ORG_ALREADY_DELETED" if state == "deleted" else "unknown-space")
        assert not registry.calls
        assert app.space_ids() == {sid}
        assert app._runtime.facade.read_text(sid, ORG_META_DOC) == before
        assert org_create_intent(app.mobe_home, org) is None
    finally:
        app.close()


@pytest.mark.parametrize("transition", ["before-lookup", "after-storage-create"])
def test_run_org_create_checks_inactive_state_without_claim_preparation(tmp_path, monkeypatch, transition):
    sid = str(uuid4())
    org = f"group-{sid}"
    app = IsolatedOrgApp(tmp_path, node_id="node-test")
    try:
        fs = app._runtime.facade
        service = make_org_network_service(
            fs=fs, home=app.mobe_home, node_id=app.node_id, owner=app.owner,
            invalid_devices=InvalidDeviceQuarantine(), network_isolated=True,
        )
        create = fs.create_space
        if transition == "before-lookup":
            create(org, space_id=sid)
            add_left_org(app.mobe_home, org)
        else:
            def create_then_leave(name, *, space_id=None):
                info = create(name, space_id=space_id)
                if space_id == sid:
                    add_left_org(app.mobe_home, org)
                return info

            monkeypatch.setattr(fs, "create_space", create_then_leave)
        with pytest.raises(OrgFsError) as refused:
            run_org_create(service, org, claimed_space_id=sid, initial_name="Original")
        assert refused.value.code == "unknown-space"
        assert app.space_ids() == {sid}
        assert not app.owner_cell_calls
        assert not app.tailnet_ids()
    finally:
        app.close()


class _EmptyAgents:
    def list(self) -> list[object]:
        return []


@pytest.mark.parametrize("default", [False, True])
@pytest.mark.parametrize(
    ("write_error", "expected_reason"),
    [
        (OrgFsError("checkout-io", {"message": "disk busy"}), "checkout-io"),
        (OrgFsError("stale-write", {"message": "create-only target already exists"}), "stale-write"),
        (OSError("device row write io"), "OSError"),
    ],
)
def test_org_create_any_device_row_write_error_keeps_org_active_and_later_publish_self_writes_row(
    tmp_path, monkeypatch, default, write_error, expected_reason
):
    sid = str(uuid4())
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-test", registry_claim=registry)
    app.state_dir.chmod(0o700)
    app.agents = _EmptyAgents()
    try:
        with monkeypatch.context() as fault:
            def fail_put_device(_self, _org, _device):
                raise write_error

            fault.setattr(OrgFsDirectoryStore, "put_device", fail_put_device)
            if default:
                created = claim_and_create_default_org(app, "Original").created
            else:
                created = ipc_org_create(app, {"name": "Original", "spaceId": sid})

        assert created is not None
        org = created["org"]
        space_id = created["spaceId"]
        assert created["published"] is False
        assert created["devicePublished"] is False
        assert org_create_intent(app.mobe_home, org) is None
        meta = json.loads(app._runtime.facade.read_text(space_id, ORG_META_DOC)[0])
        assert meta["state"] == "active"
        skipped_events = [
            fields for level, name, fields in app.events
            if level == "warn" and name == "org.org.create.publish-skipped"
        ]
        assert skipped_events == [{"org": org, "reason": expected_reason}]
        store = OrgFsDirectoryStore(app._runtime.facade)
        assert store.list_devices(org) == []

        recovered = publish_self_for_app(app)
        assert recovered["published"] == [org]
        assert recovered["errors"] == []
        devices = store.list_devices(org)
        assert [(d.owner, d.device_id) for d in devices] == [(app.owner, app.node_id)]
    finally:
        app.close()


def test_default_org_create_concurrent_publish_self_for_app_succeeds(tmp_path, monkeypatch):
    registry = FakeOrgRegistryBackend()
    hosts = ActorHostRegistry()
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-test",
        registry_claim=registry,
        actor_host=hosts,
    )
    app.state_dir.chmod(0o700)
    app.agents = _EmptyAgents()
    at_seam = threading.Event()
    publish_done = threading.Event()
    publish_outcomes: list[dict[str, object]] = []
    state = {"armed": False, "target_tid": None, "space_id": None}
    import mobe.core.domain.cells.kinds.org.network.ipc as ipc_mod

    orig_ensure_cell = ipc_mod.ensure_owner_org_cell
    orig_write_row = OrgFsDirectoryStore._write_device_row

    def ensure_cell_and_spawn_publish(target_app, *, org, space_id, parent=None):
        res = orig_ensure_cell(target_app, org=org, space_id=space_id, parent=parent)
        if target_app is app and not state["armed"]:
            state["armed"] = True
            state["target_tid"] = threading.get_ident()
            state["space_id"] = space_id

            def _bg() -> None:
                try:
                    assert at_seam.wait(timeout=10.0)
                    publish_outcomes.append(publish_self_for_app(app))
                finally:
                    publish_done.set()

            threading.Thread(target=_bg, daemon=True).start()
        return res

    def sync_at_first_create_row(self_store, space_id, path, value, version, *, atomic):
        if (
            state["armed"]
            and threading.get_ident() == state["target_tid"]
            and space_id == state["space_id"]
            and version is None
        ):
            state["armed"] = False
            at_seam.set()
            assert publish_done.wait(timeout=10.0)
        return orig_write_row(self_store, space_id, path, value, version, atomic=atomic)

    monkeypatch.setattr(ipc_mod, "ensure_owner_org_cell", ensure_cell_and_spawn_publish)
    monkeypatch.setattr(OrgFsDirectoryStore, "_write_device_row", sync_at_first_create_row)
    try:
        outcome = claim_and_create_default_org(app, "Original")
        assert outcome.created is not None
        org = outcome.created["org"]
        space_id = outcome.created["spaceId"]
        assert outcome.created["published"] is True
        assert publish_outcomes and publish_outcomes[0]["published"] == [org]
        meta = json.loads(app._runtime.facade.read_text(space_id, ORG_META_DOC)[0])
        assert meta["state"] == "active"
        devices = OrgFsDirectoryStore(app._runtime.facade).list_devices(org)
        assert [(d.owner, d.device_id) for d in devices] == [(app.owner, app.node_id)]
    finally:
        app.close()
        hosts.shutdown()
