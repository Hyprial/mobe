"""Controlled account inputs and fail-closed invitation runner preflight."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.configuration.network_profile import DEFAULT_PROFILE
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE
from mobe.identity import HomeBinding, write_settings_identity

ROOT = Path(__file__).resolve().parents[5]
E2E = ROOT / "contract/e2e"
ISSUER = "https://127.0.0.1:18800"


@pytest.fixture(scope="module")
def scenario():
    return runpy.run_path(str(E2E / "run-tailcat-org-invite-join.py"))


@pytest.fixture
def controlled_input(tmp_path):
    accounts = tmp_path / "accounts.json"
    accounts.write_text(json.dumps({
        "origin": ISSUER,
        "accounts": [{"email": f"tester-{i}@example.test", "password": f"private-{i}"} for i in range(1, 4)],
    }), encoding="utf-8")
    return {
        "MOBE_E2E_ISSUER": ISSUER,
        "MOBE_E2E_CA_FILE": str(tmp_path / "issuer.pem"),
        "MOBE_E2E_ACCOUNTS_FILE": str(accounts),
    }


def test_controlled_fixture_uses_join_proof_client(scenario, controlled_input):
    settings = scenario["load_verified_invite_accounts"](controlled_input)
    assert settings.profile.issuer == ISSUER
    assert settings.profile.client_id == CLIENT_AUDIENCE
    assert [account.index for account in settings.accounts] == [0, 1, 2]
    assert settings.ca_file == Path(controlled_input["MOBE_E2E_CA_FILE"])
    assert "private-" not in repr(settings)
    with pytest.raises(scenario["PrerequisiteUnavailable"], match="invalid MOBE_E2E_CA_FILE"):
        settings.require_reachable()


@pytest.mark.parametrize("issuer", [DEFAULT_PROFILE.issuer, "https://other.example.test"])
def test_rejects_account_origin_mismatch(scenario, controlled_input, issuer):
    controlled_input["MOBE_E2E_ISSUER"] = issuer
    with pytest.raises(scenario["PrerequisiteUnavailable"], match="controlled HTTPS issuer") as caught:
        scenario["load_verified_invite_accounts"](controlled_input)
    assert issuer not in str(caught.value)


@pytest.mark.parametrize("suffix", ["", ".", ":8443"])
def test_matching_production_origin_is_blocked_at_both_entries(scenario, controlled_input, monkeypatch, suffix):
    load = scenario["load_verified_invite_accounts"]
    settings = load(controlled_input)
    issuer = DEFAULT_PROFILE.issuer + suffix
    path = Path(controlled_input["MOBE_E2E_ACCOUNTS_FILE"])
    path.write_text(path.read_text().replace(ISSUER, issuer))
    controlled_input["MOBE_E2E_ISSUER"] = issuer
    with pytest.raises(scenario["PrerequisiteUnavailable"], match="controlled HTTPS issuer"):
        load(controlled_input)
    profile = type(settings.profile)(org=settings.profile.org, issuer=issuer, client_id=CLIENT_AUDIENCE)
    monkeypatch.setattr(type(settings), "http_request", lambda self: pytest.fail("production request"))
    with pytest.raises(scenario["PrerequisiteUnavailable"], match="production issuer"):
        type(settings)(profile, settings.ca_file, settings.accounts).require_reachable()


def test_production_health_marker_blocks_an_alias(scenario, controlled_input, monkeypatch):
    settings = scenario["load_verified_invite_accounts"](controlled_input)
    monkeypatch.setattr(type(settings), "http_request", lambda self: lambda *a, **kw: (200, {"environment": "production"}, []))
    with pytest.raises(scenario["PrerequisiteUnavailable"], match="production issuer"):
        settings.require_reachable()


def test_fixture_login_pins_tls_and_adopts_committed_identity(scenario, controlled_input, monkeypatch):
    load = scenario["load_verified_invite_accounts"]
    settings = load(controlled_input)
    calls = []
    identity = SimpleNamespace(owner="owner", user_id="account")
    daemon = SimpleNamespace(env={}, use_committed_tailcat_identity=lambda *args: calls.append(args))
    monkeypatch.setattr(type(settings), "http_request", lambda self: None)

    def login(candidate, profile, binary, account, **kwargs):
        assert candidate is daemon and profile == settings.profile
        assert binary == "sidecar" and account is settings.accounts[1]
        assert kwargs["derp"] == {"host": "127.0.0.1"}
        assert daemon.env["SSL_CERT_FILE"] == str(settings.ca_file)
        return identity

    monkeypatch.setitem(load.__globals__, "staging_login_account", login)
    assert settings.login(daemon, 1, "sidecar", {"host": "127.0.0.1"}) is identity
    assert calls == [(identity.owner, identity.user_id, ISSUER)]


@pytest.mark.parametrize(("script", "scenario_id", "status"), [
    ("run-two-machine-roundtrip.py", "E2E-001", 2),
    ("run-tailcat-org-invite-join.py", "E2E-025", 3),
    ("run-remote-drop-no-rebuild.py", "E2E-028", 2),
    ("run-service-grant.py", "E2E-033", 3),
])
def test_missing_controlled_input_blocks_before_topology(script, scenario_id, status, monkeypatch, tmp_path, capsys):
    for name in ("MOBE_E2E_ISSUER", "MOBE_E2E_CA_FILE", "MOBE_E2E_ACCOUNTS_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path))
    monkeypatch.setattr(sys, "argv", [script])
    main = runpy.run_path(str(E2E / script))["main"]
    for name in ("_run", "run_docker", "_binaries"):
        monkeypatch.setitem(main.__globals__, name, lambda *args, **kwargs: pytest.fail("topology started"))
    assert main() == status
    terminal = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT BLOCKED")]
    assert len(terminal) == 1 and terminal[0].startswith(f"RESULT BLOCKED {scenario_id}")
    assert "MOBE_E2E_ISSUER" in terminal[0]


def test_loopback_daemon_requires_the_expected_committed_account(scenario, tmp_path):
    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "a", tailcat_forwarding=True)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    owner = "alice"
    user_id = scenario["paired_user_id"](owner)
    issuer = scenario["E2E_TEST_ISSUER"]
    write_settings_identity(owner, mode="oidc", issuer=issuer, user_id=user_id,
                            home_account=HomeBinding(issuer, user_id, owner), environ={}, mobe_home=home)
    daemon.use_committed_tailcat_identity(owner, user_id, issuer)
    assert not {"MOBE_OWNER", "MOBE_USER_ID"}.intersection(daemon.env)
    daemon.require_no_external_triggers()
    with pytest.raises(AssertionError, match="expected committed identity"):
        daemon.use_committed_tailcat_identity(owner, scenario["paired_user_id"]("bob"), issuer)
