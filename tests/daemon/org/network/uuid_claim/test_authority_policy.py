"""Root organization authority policy lives in the replicated ACL space."""

import json

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org, ipc_org_create
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

from .support import FakeOrgRegistryBackend, IsolatedOrgApp, canonical_uuid4
from .test_org_uuid_claim import _direct_service


@pytest.fixture
def app(tmp_path):
    application = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=FakeOrgRegistryBackend())
    try:
        yield application
    finally:
        application.close()


def _policy(app, created):
    return json.loads(app._runtime.facade.read_text(created["aclSpaceId"], "policy/authorities.json")[0])


def test_root_templates_only_choose_initial_policy(app):
    default = claim_and_create_default_org(app, "Research").created
    ordinary = ipc_org_create(app, {"name": "Research", "spaceId": canonical_uuid4()})
    assert _policy(app, default) == {"policy": "same-account-auto", "authorities": ["node-a"]}
    assert _policy(app, ordinary) == {"policy": "owner-grant", "authorities": ["node-a"]}
    child = ipc_org_create(app, {"name": "Child", "spaceId": canonical_uuid4(), "parent": ordinary["org"]})
    with pytest.raises(OrgFsError, match="unknown-doc"):
        _policy(app, child)


def test_owner_switches_policy_and_cannot_remove_last_authority(app):
    params = {"name": "Research", "spaceId": canonical_uuid4()}
    created = ipc_org_create(app, params)
    service = _direct_service(app)
    org = created["org"]
    service.configure_authorities(org, policy="same-account-auto")
    ipc_org_create(app, params)
    assert _policy(app, created)["policy"] == "same-account-auto"
    with pytest.raises(OrgNetworkError) as refused:
        service.configure_authorities(org, remove="node-a")
    assert refused.value.code == "LAST_AUTHORITY_REFUSED"
    with pytest.raises(OrgNetworkError) as missing:
        service.configure_authorities(org, add="unregistered")
    assert missing.value.code == "DEVICE_NOT_FOUND"
    assert _policy(app, created)["authorities"] == ["node-a"]


def test_owner_add_transfer_and_reject_foreign_editor(app):
    from tests.support.tailnet_membership import member

    created = ipc_org_create(app, {"name": "Research", "spaceId": canonical_uuid4()})
    org = created["org"]
    service = _direct_service(app)
    table = app._forwarding_supervisor.tailnets[created["spaceId"]]
    for device in ("node-b", "node-c"):
        table["members"][device] = member(app.owner, device)
    service.configure_authorities(org, add="node-b")
    service.configure_authorities(org, add="node-c", remove="node-a")
    assert _policy(app, created)["authorities"] == ["node-b", "node-c"]
    service._owner = "outsider"
    with pytest.raises(OrgNetworkError) as denied:
        service.configure_authorities(org, add="node-a")
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"


def test_stale_update_reapplies_only_the_requested_device(app, monkeypatch):
    from tests.support.tailnet_membership import member

    created = ipc_org_create(app, {"name": "Research", "spaceId": canonical_uuid4()})
    service = _direct_service(app)
    table = app._forwarding_supervisor.tailnets[created["spaceId"]]
    for device in ("node-b", "node-c"):
        table["members"][device] = member(app.owner, device)
    fs = app._runtime.facade
    original = fs.write_text
    writes = []

    def concurrent(space_id, path, content, **options):
        if path == "policy/authorities.json":
            writes.append(options["expect_version"])
            if len(writes) == 1:
                earlier = {"policy": "same-account-auto", "authorities": ["node-a", "node-b"]}
                original(space_id, path, json.dumps(earlier), **options)
        return original(space_id, path, content, **options)

    monkeypatch.setattr(fs, "write_text", concurrent)
    service.configure_authorities(created["org"], add="node-c")
    assert len(set(writes)) == 2
    assert _policy(app, created) == {"policy": "same-account-auto", "authorities": ["node-a", "node-b", "node-c"]}


def test_reconcile_applies_current_root_document_to_the_local_transport(app):
    from tests.support.tailnet_membership import member

    created = ipc_org_create(app, {"name": "Research", "spaceId": canonical_uuid4()})
    service = _direct_service(app)
    sidecar = app._forwarding_supervisor
    table = sidecar.tailnets[created["spaceId"]]
    table["members"]["node-b"] = member(app.owner, "node-b")
    service.configure_authorities(created["org"], add="node-b")
    service.reconcile_authorities()
    calls = [p for op, p in sidecar.calls if op == "authority-set"]
    assert calls == [{"tailnetId": created["spaceId"], "deviceIds": ["node-a", "node-b"]}]
    assert service._tailnet_status().tailnet(created["spaceId"]).authority_device_ids == ("node-a", "node-b")
    service.configure_authorities(created["org"], remove="node-a")
    assert service._tailnet_status().tailnet(created["spaceId"]).role == "member"


def test_the_order_in_which_devices_were_added_is_kept(app):
    from mobe.core.domain.cells.kinds.org.network.authorities import first_authority
    from tests.support.tailnet_membership import member

    created = ipc_org_create(app, {"name": "Research", "spaceId": canonical_uuid4()})
    org, service = created["org"], _direct_service(app)
    table = app._forwarding_supervisor.tailnets[created["spaceId"]]
    for device in ("node-c", "node-b"):
        table["members"][device] = member(app.owner, device)
        service.configure_authorities(org, add=device)
    assert _policy(app, created)["authorities"] == ["node-a", "node-c", "node-b"]
    assert first_authority(app._runtime.facade, created["spaceId"]) == "node-a"
    service.reconcile_authorities()
    assert service._tailnet_status().tailnet(created["spaceId"]).authority_device_ids == ("node-a", "node-b", "node-c")
    count = len([op for op, _ in app._forwarding_supervisor.calls if op == "authority-set"])
    service.reconcile_authorities()
    assert len([op for op, _ in app._forwarding_supervisor.calls if op == "authority-set"]) == count
    service.configure_authorities(org, remove="node-a")
    assert first_authority(app._runtime.facade, created["spaceId"]) == "node-c"
