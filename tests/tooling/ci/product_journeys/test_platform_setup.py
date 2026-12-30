"""Verify the isolated platform's independent pending, denied and allowed sessions."""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def setup(monkeypatch):
    root = Path(__file__).resolve().parents[4] / "contract/e2e"
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.syspath_prepend(str(root / "product"))
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    return importlib.import_module("_platform_setup")


def scopes(service):
    status, result = service.respond("GET", "/open-apis/application/v6/scopes", {}, b"")
    assert status == 200
    return [row["scope_name"] for row in result["data"]["scopes"] if row["grant_status"] == 1]


@pytest.mark.parametrize(("choice", "expected"), [
    ("pending", "authorization_pending"), ("deny", "access_denied"),
])
def test_refusing_or_waiting_cannot_return_credentials_or_scopes(setup, choice, expected):
    with setup.SetupService() as service:
        service.choose(choice)
        assert service.registration("init", {}) == {}
        assert service.registration("begin", {"expires_in": 10})["expires_in"] == 10
        result = service.registration("poll", {"client_id": "unused", "client_secret": "unused"})
        assert result["error"] == expected
        assert not {"client_id", "client_secret"}.intersection(result)
        assert service.snapshot() == {"started": 1, "polled": 1, "refused": int(choice == "deny"),
                                      "granted": False, "accepted": 0, "scopeReads": 0, "tenantScopes": []}
        assert scopes(service) == []


def test_success_requires_the_sdk_poll_and_is_not_shared_between_homes(setup):
    with setup.SetupService() as service, setup.SetupService() as other:
        service.choose("accept")
        assert not scopes(service)
        result = service.registration("poll", {})
        setup.assert_isolated_app_id(result["client_id"])
        assert result["client_secret"] == setup.FAKE_APP_SECRET
        assert service.snapshot()["scopeReads"] == 0
        assert service.snapshot()["tenantScopes"] == []
        assert scopes(service) == ["im:message", "im:message.group_at_msg:readonly"]
        assert service.snapshot()["scopeReads"] == 1
        assert service.snapshot()["tenantScopes"] == ["im:message", "im:message.group_at_msg:readonly"]
        assert set(service.snapshot()) == {"started", "polled", "refused", "accepted", "granted",
                                           "scopeReads", "tenantScopes"}
        assert other.snapshot()["scopeReads"] == 0
        assert not scopes(other)
        assert other.registration("poll", {}) == {"error": "authorization_pending"}
        with pytest.raises(ValueError, match="unknown decision"):
            other.choose("other")


def test_retry_cannot_use_the_previous_scope_receipt(setup):
    with setup.SetupService() as service:
        service.choose("accept")
        service.registration("poll", {})
        assert scopes(service)
        service.registration("poll", {})
        assert service.snapshot()["scopeReads"] == 0
        assert not service.snapshot()["tenantScopes"]
        assert scopes(service)
        assert service.snapshot()["scopeReads"] == 1
