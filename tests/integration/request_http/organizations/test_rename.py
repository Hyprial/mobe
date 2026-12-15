"""Exercise display-name writes through the actual local-operator HTTP surface."""

import pytest

from mobe.identity import HomeBinding, write_settings_identity
from tests.integration.request_http.conftest import OWNER, UNIT_USER_ID
from tests.integration.request_http.test_org_http_live import (
    org_daemon as org_daemon,
    org_http_server as org_http_server,
)
from tests.support.org_keys import create_params, org_key


@pytest.fixture
def isolation(isolation):
    issuer = "https://issuer.invalid"
    isolation.env.pop("MOBE_USER_ID")
    isolation.env.pop("MOBE_OWNER")
    write_settings_identity(
        OWNER, mode="oidc", issuer=issuer, user_id=UNIT_USER_ID,
        home_account=HomeBinding(issuer, UNIT_USER_ID, OWNER),
        environ={}, mobe_home=isolation.home,
    )
    return isolation


def test_owner_renames_only_one_of_two_same_name_organizations(org_http_server):
    def request(method, body):
        status, _, payload = org_http_server.request("POST", f"/daemon/request/{method}", body=body)
        assert status == 200, payload
        return payload["result"]

    first, second = (create_params(org_key(tag)) for tag in ("first", "second"))
    first["name"] = second["name"] = "重名 工作组 / 文档"
    created = request("org.create", first)
    other = request("org.create", second)
    assert created["spaceId"] != other["spaceId"]
    renamed = {"spaceId": first["spaceId"], "name": "新 名称"}
    assert request("org.rename", renamed) == renamed
    resumed = request("org.create", first)
    assert resumed["name"] == renamed["name"]
    assert resumed["spaceId"] == created["spaceId"]
    assert resumed["aclSpaceId"] == created["aclSpaceId"]
    assert resumed["space"]["name"] == created["space"]["name"]
    rows = request("org.list", {})["orgs"]
    assert {row["spaceId"]: row["name"] for row in rows} == {
        first["spaceId"]: renamed["name"],
        second["spaceId"]: second["name"],
    }
