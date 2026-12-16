"""Real HTTP, daemon and OrgFS with isolated login, seeded exposure and local membership fixture."""

import time

import pytest

from mobe.core.edge.services.forwarding.store import ExposureStore
from mobe.identity import HomeBinding, OIDC_IDENTITY_MODE, write_settings_identity
from tests.daemon.service_grants.binding import ISSUER, commit_login
from tests.daemon.service_grants.gateway_kind.test_grant_on_exposure_kind import GATEWAY, GATEWAY_PORT
from tests.integration.request_http.conftest import NODE, OWNER, UNIT_USER_ID
from tests.integration.request_http.test_org_http_live import (
    org_daemon as org_daemon,
    org_http_server as org_http_server,
)
from tests.support.org_keys import create_params, org_key


@pytest.fixture
def isolation(isolation):
    isolation.env.pop("MOBE_USER_ID")
    isolation.env.pop("MOBE_OWNER")
    commit_login(isolation.home, 1)
    write_settings_identity(
        OWNER, mode=OIDC_IDENTITY_MODE, issuer=ISSUER, user_id=UNIT_USER_ID,
        home_account=HomeBinding(ISSUER, UNIT_USER_ID, OWNER),
        environ={}, mobe_home=isolation.home,
    )
    ExposureStore(isolation.state / "network-exposures.json").set(GATEWAY)
    return isolation


def _request(http, method, params):
    status, _, payload = http.request("POST", f"/daemon/request/{method}", body=params)
    assert status == 200, payload
    assert payload["ok"] is True
    assert payload["dispatch"] == "dispatched"
    return payload["result"]


@pytest.mark.parametrize("device", ["@members", f"{OWNER}/{NODE}"], ids=["permanent", "expiring"])
def test_gateway_grant_read_revoke_and_readback(org_http_server, device):
    http = org_http_server
    org = org_key("service-sharing")
    created = _request(http, "org.create", create_params(org))
    assert created["devicePublished"] is True
    scope = {"org": org, "port": GATEWAY_PORT}
    params = {**scope, "device": device, "name": "models", "protocol": "http"}
    if device != "@members":
        params["expiresAtMs"] = time.time_ns() // 1_000_000 + 3 * 86_400_000

    result = _request(http, "service.grant", params)
    assert result["updated"] is False
    grant = result["grant"]
    assert grant["grantor"] == OWNER
    assert grant["recipient"] == ("@members" if device == "@members" else {"owner": OWNER, "deviceId": NODE})
    assert grant["expiresAtMs"] == params.get("expiresAtMs")
    assert grant["effective"] is True
    assert grant["hasCredential"] is False
    assert grant["service"] == {
        "kind": "model-gateway", "deviceId": NODE, "port": GATEWAY_PORT, "name": "models", "protocol": "http",
    }

    if device != "@members":
        status, _, error = http.request(
            "POST", "/daemon/request/service.grant", body={**params, "expiresAtMs": 0}
        )
        assert (status, error["code"], error["dispatch"]) == (400, "INVALID_ARGUMENT", "dispatched")

    listed = _request(http, "service.grants", scope)
    assert listed["granted"] == [grant]
    assert listed["unreadableOrgs"] == listed["limitedGrantors"] == []
    revoke = {"org": org, "grantId": grant["grantId"]}
    assert _request(http, "service.revoke", revoke) == {"grantId": grant["grantId"], "revoked": True}
    assert _request(http, "service.grants", scope)["granted"] == []
    [revoked] = _request(http, "service.grants", {**scope, "includeRevoked": True})["granted"]
    assert revoked["grantId"] == grant["grantId"]
    assert revoked["revokedAtMs"] is not None
    assert revoked["effective"] is False
    assert "note" not in revoked["service"]
    assert _request(http, "service.revoke", revoke)["revoked"] is False
