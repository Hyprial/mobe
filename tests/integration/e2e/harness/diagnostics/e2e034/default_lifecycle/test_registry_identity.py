"""Offline controls for the staging default cleanup's issuer and absence checks."""

from __future__ import annotations

import runpy
from pathlib import Path
from urllib.parse import parse_qs

import pytest

ROOT = Path(__file__).resolve().parents[7]
ISSUER = "https://auth-staging.example.test"


@pytest.fixture
def modules():
    registry = runpy.run_path(str(ROOT / "contract/e2e/_org_network_membership_registry.py"))
    defaults = registry["RunDefaultTracker"].__init__.__globals__
    return registry, defaults


@pytest.mark.parametrize("valid_discovery", (True, False))
def test_creator_subject_uses_the_same_opaque_token_and_issuer(modules, valid_discovery):
    registry, defaults = modules
    account = registry["StagingAccount"](0, "synthetic@example.invalid", "synthetic", "fixture")
    protected: set[str] = set()
    issuer_discovery = f"{ISSUER}/.well-known/openid-configuration"
    userinfo = f"{ISSUER}/api/auth/oauth2/userinfo"
    calls: list[str] = []

    def http(url, *, method, headers, body):
        calls.append(url)
        if url == f"{ISSUER}/api/auth/device/code":
            assert method == "POST"
            assert parse_qs(body.decode()) == {"client_id": ["mobe"], "scope": ["openid"]}
            return 200, {"device_code": "synthetic-device", "user_code": "synthetic-code"}, []
        if url == f"{ISSUER}/api/auth/oauth2/token":
            return 200, {"access_token": "opaque-synthetic-token"}, []
        if url == issuer_discovery:
            assert "authorization" not in headers
            endpoint = userinfo if valid_discovery else "https://other.example.test/userinfo"
            return 200, {"issuer": ISSUER, "userinfo_endpoint": endpoint}, []
        assert url == userinfo and headers["authorization"] == "Bearer opaque-synthetic-token"
        return 200, {"sub": "ou_0123456789abcdef"}, []

    token = registry["mint_mobe_access_token"](
        ISSUER, account, account_index=0, http_request=http, approve_fn=lambda *_a, **_kw: None,
        protected=protected,
    )
    resolve = defaults["verified_account_uid"]
    if valid_discovery:
        assert resolve(ISSUER, account, access_token=token, protected=protected, http_request=http) == "ou_0123456789abcdef"
        assert calls[-1] == userinfo
        assert {"opaque-synthetic-token", "ou_0123456789abcdef", "u.ou_0123456789abcdef"} <= protected
    else:
        with pytest.raises(defaults["RegistryFatalFailure"], match="userinfo discovery failed"):
            resolve(ISSUER, account, access_token=token, protected=protected, http_request=http)
        assert calls[-1] == issuer_discovery


def test_generic_404_is_not_a_verified_default_absence(modules):
    registry, _ = modules
    observed: list[int] = []
    with pytest.raises(registry["ScenarioFailure"], match="default lookup failed"):
        registry["registry_get_default"](
            ISSUER, "opaque-synthetic-token", on_status=observed.append,
            http_request=lambda *_a, **_kw: (404, {}, []),
        )
    assert observed == [404]
