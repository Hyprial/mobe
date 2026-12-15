"""Display-name changes travel with the owner-controlled directory metadata."""

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.daemon.org.cell_actor.test_org_cell_actor import joined_org as joined_org


def test_members_receive_the_name_but_cannot_change_it(joined_org):
    owner, member, key, space_id = joined_org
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


def test_rename_missing_uuid_reports_unknown_space(joined_org):
    owner, _, _, _ = joined_org
    missing = "da98ae46-8062-4794-810b-345c21525c14"
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(owner, "org.rename", {"spaceId": missing, "name": "New name"})
    assert refused.value.code == "unknown-space"
    assert refused.value.data == {"spaceId": missing}
