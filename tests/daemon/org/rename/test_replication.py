"""Display-name changes travel with the owner-controlled directory metadata."""

import pytest

from mobe.core.domain.cells.kinds.org.network.preview import read
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.daemon.org.cell_actor.test_org_cell_actor import joined_org as joined_org


def test_members_receive_the_name_but_cannot_change_it(joined_org):
    owner, member, key, space_id = joined_org
    assert read(owner.mobe_home, space_id) == {}
    assert not any(op == "invite-project-v1" for op, _ in owner._forwarding_supervisor.calls)
    first = METHOD_REGISTRY.invoke(member, "org.list", {})["orgs"][0]
    fs = member._require_orgfs_runtime().facade
    before = fs.space_meta(space_id)
    roster = fs.members(space_id)
    value = {"name": "协作 / 研发组", "spaceId": space_id}
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(member, "org.rename", value)
    assert refused.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    with pytest.raises(OrgFsError) as direct:
        fs.update_space_meta(space_id, {"orgName": value["name"]})
    assert direct.value.code == "not-owner"
    assert fs.space_meta(space_id) == before
    assert METHOD_REGISTRY.invoke(owner, "org.rename", value) == value
    refreshed = METHOD_REGISTRY.invoke(member, "org.list", {})["orgs"][0]
    assert refreshed == {**first, "name": value["name"]}
    assert refreshed["org"] == key
    assert fs.space_meta(space_id)["aclSpaceId"] == before["aclSpaceId"]
    assert fs.members(space_id) == roster


def test_projection_must_close_even_after_the_sidecar_loses_support(joined_org, monkeypatch):
    owner, _, org, space_id = joined_org
    supervisor = owner._forwarding_supervisor
    port = owner._tailnet_service
    fs = owner._require_orgfs_runtime().facade
    before = fs.space_meta(space_id)["orgName"]
    value = {"name": "New name", "spaceId": space_id}
    monkeypatch.setattr(supervisor, "invite_preview_capable", True, raising=False)
    assert port.invite_preview_capable
    revisions = []

    def project(params, *, invalidate):
        assert params["expectedRevision"] == len(revisions)
        revisions.append(invalidate)
        row = supervisor.tailnets[space_id]["invites"][params["inviteId"]]["decision"]
        assert row["generation"] == params["generation"]
        row.update(revision=len(revisions), active=not invalidate)
        return {"revision": len(revisions), "active": not invalidate}

    with monkeypatch.context() as enabled:
        enabled.setattr(port, "project_invitation", project)
        METHOD_REGISTRY.invoke(owner, "org.invite", {"org": org})
    assert revisions == [False]
    supervisor.invite_preview_capable = False
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(owner, "org.rename", value)
    assert refused.value.code == "unavailable"
    assert fs.space_meta(space_id)["orgName"] == before
    assert [row["phase"] for row in read(owner.mobe_home, space_id).values()] == ["closing"]
    supervisor.invite_preview_capable = True
    monkeypatch.setattr(port, "project_invitation", project)
    assert METHOD_REGISTRY.invoke(owner, "org.rename", value) == value
    assert revisions == [False, True]
    assert [row["phase"] for row in read(owner.mobe_home, space_id).values()] == ["closed"]


def test_rename_missing_uuid_reports_unknown_space(joined_org):
    owner, _, _, _ = joined_org
    missing = "da98ae46-8062-4794-810b-345c21525c14"
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(owner, "org.rename", {"spaceId": missing, "name": "New name"})
    assert refused.value.code == "unknown-space"
    assert refused.value.data == {"spaceId": missing}
