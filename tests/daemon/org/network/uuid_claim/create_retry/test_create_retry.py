"""Organization creation must recover the same local directory identity."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.domain.cells.kinds.org.network.create.claim import run_org_create
from mobe.core.domain.cells.kinds.org.network.create.handler import claim_and_create_default_org, ipc_org_create
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceQuarantine
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.domain.cells.kinds.org.network.state import add_left_org, org_create_intent
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import spaces
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError
from tests.daemon.org.network.uuid_claim.support import FakeOrgRegistryBackend, IsolatedOrgApp
from tests.daemon.orgfs.create_retry.support import FIRST, SECOND, fail_create_and_cleanup, space_path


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
        service = OrgNetworkService(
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
