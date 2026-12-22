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


@pytest.fixture
def ordinary_service(isolation):
    from mobe.identity import DeviceRecord, write_device_record
    from tests.daemon.service_grants.consumer.support import device_uid, write_user_provider

    write_device_record(isolation.home, DeviceRecord(
        device_id=NODE, owner=OWNER, name=NODE, device_uid=device_uid(OWNER, NODE),
        server_public="nodekey:" + "a" * 64, client_public="nodekey:" + "b" * 64,
    ))
    port = GATEWAY_PORT + 1
    ExposureStore(isolation.state / "network-exposures.json").set({
        "port": port, "target": "tcp:127.0.0.1:3426", "proxyProtocol": "none",
    })
    for entry in ("first", "second"):
        write_user_provider(isolation.home, entry, {"API_KEY": f"synthetic-{entry}-value"})
    return port


@pytest.mark.parametrize("transport", ["http", "ipc"])
@pytest.mark.parametrize("action", ["omit", "replace", "clear"])
def test_renew_private_grant(ordinary_service, org_http_server, isolation, transport, action):
    import json

    from mobe.kernel import machine_identity
    from mobe.identity import EncryptionKey
    from mobe.kernel import daemon_request_once
    from tests.daemon.service_grants.consumer.support import device_uid

    def ipc(method, body):
        return daemon_request_once(method, body, socket_path=isolation.socket_path, timeout=15)

    http = org_http_server
    org = org_key("protected-grant")
    created = _request(http, "org.create", create_params(org))
    assert created["devicePublished"]
    scope = {"org": org, "port": ordinary_service}
    params = {**scope, "device": f"{OWNER}/{NODE}", "name": "ordinary", "protocol": "http"}
    initial = ipc("service.grant", {
        **params, "note": "private-first", "credential": {"entryId": "first", "fieldName": "API_KEY"},
    })
    assert initial["updated"] is False
    grant_id = initial["grant"]["grantId"]
    keys = EncryptionKey.Store(
        state_dir=isolation.state, kind="user", subject=UNIT_USER_ID,
        device_uid=device_uid(OWNER, NODE), identity=machine_identity(),
    )

    def read_back(expected):
        [view] = ipc("service.grants", scope)["granted"]
        assert view["grantId"] == grant_id and view["effective"]
        assert view["hasCredential"] is (expected is not None)
        assert view["service"]["note"] == (f"private-{expected}" if expected else None)
        raw = ipc("orgfs.read", {
            "spaceId": created["spaceId"], "path": f"directory/service-grants/{OWNER}/{grant_id}.json",
        })
        sealed = json.loads(raw["text"])["credential"]
        if expected:
            opened = keys.open_service_grant(
                sealed, org=org, grant_id=grant_id, grantor=OWNER, service_device=NODE,
                port=ordinary_service, recipient_owner=OWNER, recipient_device=NODE,
            )
            assert opened == f"synthetic-{expected}-value".encode()
        else:
            assert sealed is None
        return view, sealed

    def redacted(result):
        text = json.dumps(result)
        for marker in ('"note"', '"credential"', '"key"', '"sealed"', '"ciphertext"', 'API_KEY',
                       '"first"', '"second"', 'synthetic-', 'private-first', 'private-second'):
            assert marker not in text

    before, original = read_back("first")
    assert before == initial["grant"]
    if transport == "http" and action == "omit":
        for forged in (None, f"user:{OWNER}", "user:other"):
            status, _, error = http.request(
                "POST", "/daemon/request/service.grant", body={**params, "confirmedBy": forged}
            )
            assert (status, error["dispatch"]) == (400, "not-dispatched")
            redacted(error)
        assert read_back("first") == (before, original)

    renewal = {**params, "expiresAtMs": time.time_ns() // 1_000_000 + 86_400_000}
    if action == "replace":
        renewal.update(note="private-second", credential={"entryId": "second", "fieldName": "API_KEY"})
    elif action == "clear":
        renewal.update(note=None, credential=None)
    if transport == "http":
        result = _request(http, "service.grant", renewal)
        redacted(result)
    else:
        result = ipc("service.grant", renewal)
    assert result["updated"] is True
    assert result["grant"]["grantId"] == grant_id
    expected = {"omit": "first", "replace": "second", "clear": None}[action]
    after, sealed = read_back(expected)
    assert after["updatedAtMs"] is not None
    assert after["expiresAtMs"] == renewal["expiresAtMs"]
    if action == "omit":
        assert sealed == original
    listing = _request(http, "service.grants", scope)
    redacted(listing)
    public = {**after, "service": {k: v for k, v in after["service"].items() if k != "note"}}
    assert listing["granted"] == [public]
    assert result["grant"] == (public if transport == "http" else after)
