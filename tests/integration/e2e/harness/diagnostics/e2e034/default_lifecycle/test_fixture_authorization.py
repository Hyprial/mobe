"""Offline controls for protected E2E-034 authorization pacing and home reuse."""

from __future__ import annotations

import io
import runpy
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[7]


@pytest.fixture
def harness():
    return runpy.run_path(str(ROOT / "contract/e2e/run-org-network-membership.py"))


def test_device_pacer_leaves_one_idle_window_for_ten_authorizations(harness, monkeypatch):
    from _org_network_membership_fixtures import DeviceFlowPacer

    now = 0.0

    def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setitem(DeviceFlowPacer.slot.__wrapped__.__globals__, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    pacer = DeviceFlowPacer()
    starts = []
    for _ in range(10):
        with pacer.slot():
            starts.append(now)
            now += 0.25
    assert starts[:5] == [0, 1, 2, 3, 4]
    assert starts[5:] == [605.25, 606.25, 607.25, 608.25, 609.25]
    assert pacer.total_started == 10


def test_reused_home_preserves_committed_device_and_refuses_a_missing_fixture(harness, monkeypatch, tmp_path):
    from _org_network_membership_auth import LoggedInIdentity, StagingAccount, staging_login_account
    from _org_network_membership_fixtures import fixture_home, staging_fixture_run

    issuer = "https://issuer.invalid"
    account = StagingAccount(0, "tester-1@example.test", "synthetic-password")
    profile = SimpleNamespace(issuer=issuer)
    device = SimpleNamespace(owner="synthetic-owner", device_id="d.synthetic", client_public=None, server_public=None)
    snapshot = SimpleNamespace(issuer=issuer, owner=device.owner, user_id="synthetic-uid")
    subject = SimpleNamespace(issuer=issuer, user_id=snapshot.user_id)
    identity = LoggedInIdentity(account.index, snapshot.owner, snapshot.user_id, device.device_id, device)
    fresh_calls, adoptions = [], []

    def fresh(daemon, *_args, **_kwargs):
        fresh_calls.append(daemon.root)
        return identity

    def login(root, selected_account=account):
        daemon = SimpleNamespace(root=root, env={}, use_committed_tailcat_identity=lambda *params: adoptions.append(params))
        result = staging_login_account(daemon, profile, "test-binary", selected_account, checked_result_fn=object())
        return result, daemon

    monkeypatch.setitem(staging_login_account.__globals__, "_fresh_staging_login_account", fresh)
    monkeypatch.setitem(staging_login_account.__globals__, "read_onboarding_identity", lambda _home: (snapshot, device, subject))
    with staging_fixture_run() as fixtures:
        first = tmp_path / "s1-a1"
        assert login(first)[0] == identity
        for leg in ("s3-a1", "s4-a1", "s5-a1", "s6-a1", "s7-a1", "s8-authority", "s9-authority"):
            result, daemon = login(fixture_home(tmp_path, leg, "s1-a1"))
            assert result == identity and daemon.env["MOBE_NODE_ID"] == identity.device_id
        assert fresh_calls == [first]
        assert fixtures.pacer.total_started == 1
        assert adoptions == [(snapshot.owner, snapshot.user_id, issuer)] * 7
        assert fixtures.pending_clean_checks == {first}

        missing = fixture_home(tmp_path, "s3-b1", "s1-b1")
        with pytest.raises(harness["ScenarioFailure"]) as unavailable:
            login(missing)
        assert unavailable.value.code == "STAGING_FIXTURE_LOGIN_INCOMPLETE"
        with pytest.raises(harness["ScenarioFailure"]) as mismatch:
            login(first, StagingAccount(1, "tester-2@example.test", "other-synthetic-password"))
        assert mismatch.value.code == "IDENTITY_MISMATCH"
        assert fresh_calls == [first]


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
