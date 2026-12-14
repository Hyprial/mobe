"""Offline controls for E2E-034 device-flow HTTP throttling."""

from __future__ import annotations

import io
import json
import runpy
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[7]


@pytest.fixture
def harness() -> dict[str, Any]:
    return runpy.run_path(str(ROOT / "contract/e2e/run-org-network-membership.py"))


@pytest.mark.parametrize("route,retry_after,expected_sleeps", [
    ("/device", "601", []),
    ("/mobe/org-registry/orgs", "1", []),
    ("/device", None, [2, 4, 8]),
])
def test_issuer_retries_stay_within_the_route_and_time_budget(harness, monkeypatch, route, retry_after, expected_sleeps):
    from _org_network_membership_approval import default_http_request

    attempts, sleeps = [], []
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after

    class Opener:
        def open(self, request, **_kwargs):
            attempts.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url, 429, "throttled", headers, io.BytesIO(b"{}"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: Opener())
    monkeypatch.setitem(default_http_request.__globals__, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    status, _, _ = default_http_request(f"https://issuer.invalid/api/auth{route}", method="GET", headers={}, body=None)
    assert status == 429
    assert sleeps == expected_sleeps
    assert len(attempts) == 1 + len(expected_sleeps)


@pytest.mark.parametrize("header", ["Retry-After", "X-Retry-After"])
def test_device_lookup_retries_rate_limit_without_repeating_approval_session(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch, header: str,
) -> None:
    approve = harness["approve_device_code"]
    account = {"email": "tester-1@example.test", "password": "synthetic-password"}
    calls: list[tuple[str, str]] = []
    sleeps: list[float] = []

    class Opener:
        def open(self, request, timeout):
            path = urlsplit(request.full_url).path
            calls.append((request.get_method(), path))
            headers = Message()
            if path.endswith("/sign-in/email"):
                headers["Set-Cookie"] = "session=fixture; Path=/"
                payload = {}
            elif path.endswith("/get-session"):
                payload = {"user": {"email": account["email"], "emailVerified": True}}
            elif path.endswith("/device") and calls.count(("GET", path)) == 1:
                headers[header] = "7"
                raise urllib.error.HTTPError(request.full_url, 429, "throttled", headers, io.BytesIO(b"{}"))
            else:
                payload = {"success": True}
            response = io.BytesIO(json.dumps(payload).encode())
            response.status = 200
            response.headers = headers
            return response

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: Opener())
    monkeypatch.setitem(approve.__globals__, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    approve("https://issuer.invalid", account, "ABCD-EFGH", account_index=0)
    assert sleeps == [7]
    assert calls == [
        ("POST", "/api/auth/sign-in/email"), ("GET", "/api/auth/get-session"),
        ("GET", "/api/auth/device"), ("GET", "/api/auth/device"),
        ("POST", "/api/auth/device/approve"),
    ]
