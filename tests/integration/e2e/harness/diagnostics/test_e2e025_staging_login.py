"""E2E-025's command line: loopback by default, attended staging login on request.

Decision record (E2E-025 staging login-time environment, 2026-12-11):
- Verifies that _staging_login sets MOBE_FORWARDING=off and assigns a
  device-shaped MOBE_NODE_ID (8+ chars matching ^[A-Za-z0-9][A-Za-z0-9._:-]*$)
  synced to daemon.node_id before starting mobe login, mirroring E2E-034's
  staging_login_account so the login-time daemon does not fail with
  FORWARDING_TARGET_INVALID or short-label device-id schema errors.
"""

from __future__ import annotations

import io
import json
import re
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.configuration.network_profile import (
    DEFAULT_PROFILE,
    NetworkProfile,
    read_profile,
    write_profile,
)

SCENARIO = Path(__file__).resolve().parents[5] / "contract/e2e/run-tailcat-org-invite-join.py"
STAGING = "https://staging.example"
TOKEN_MARKER = "synthetic-refresh-token-marker"
LOOPBACK_BLOCKED = "RESULT BLOCKED E2E-025 tailcat-org-invite-join: sidecar or relay fixture unavailable"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


@pytest.fixture(scope="module")
def scenario() -> dict[str, Any]:
    return runpy.run_path(str(SCENARIO))


def _profile(scenario, *argv: str) -> NetworkProfile | None:
    return scenario["staging_profile"](scenario["parse_args"](list(argv)))


def _blocked(scenario, *argv: str) -> str:
    with pytest.raises(scenario["PrerequisiteUnavailable"]) as blocked:
        _profile(scenario, *argv)
    return str(blocked.value)


def test_loopback_daemon_requires_the_expected_committed_account(scenario, tmp_path) -> None:
    from mobe.identity import HomeBinding, write_settings_identity

    daemon = scenario["IsolatedDaemon"](Path(sys.executable), tmp_path, "a", tailcat_forwarding=True)
    home = tmp_path / "home"
    home.mkdir(mode=0o700, exist_ok=True)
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


def test_no_arguments_keep_the_loopback_mode(scenario) -> None:
    args = scenario["parse_args"]([])
    assert (args.issuer, args.profile, args.client_id) == (None, None, None)
    assert scenario["staging_profile"](args) is None


@pytest.mark.parametrize(
    "argv",
    [
        ["--client-id", "mobe"],
        ["--issuer", STAGING, "--profile", "profile.json"],
        ["--iss", STAGING],
        ["positional"],
    ],
)
def test_invalid_arguments_exit_with_a_fixed_message(scenario, capsys, argv) -> None:
    with pytest.raises(SystemExit) as exited:
        scenario["parse_args"](argv)
    assert exited.value.code == 2
    error = capsys.readouterr().err
    assert "invalid arguments; use --issuer with an optional --client-id, or --profile" in error
    assert STAGING not in error and "positional" not in error


def test_issuer_defaults_to_the_join_proof_client(scenario) -> None:
    profile = _profile(scenario, "--issuer", STAGING)
    assert profile == NetworkProfile(org="e2e-025", issuer=STAGING, client_id="mobe")
    assert _profile(scenario, "--issuer", STAGING, "--client-id", "mobe") == profile


def test_profile_file_is_read_and_validated(scenario, tmp_path) -> None:
    expected = NetworkProfile(org="staging", issuer=STAGING, client_id="mobe")
    path = write_profile(expected, mobe_home=tmp_path)
    assert _profile(scenario, "--profile", str(path)) == read_profile(path) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["--issuer", "http://staging.example"],
        ["--issuer", "https://user@staging.example"],
        ["--issuer", "https://:443"],
        ["--profile", "missing-profile.json"],
    ],
)
def test_invalid_staging_profiles_are_blocked(scenario, monkeypatch, tmp_path, argv) -> None:
    monkeypatch.chdir(tmp_path)
    assert _blocked(scenario, *argv) == "invalid staging profile"


@pytest.mark.parametrize("suffix", ["", "."])
def test_production_issuer_is_blocked(scenario, suffix) -> None:
    assert _blocked(scenario, "--issuer", DEFAULT_PROFILE.issuer + suffix) == (
        "requires a non-production OIDC issuer"
    )


def test_login_client_must_be_the_join_proof_client(scenario, tmp_path) -> None:
    message = "login client must be the org join proof client mobe (KP-272)"
    assert _blocked(scenario, "--issuer", STAGING, "--client-id", "hyprial-cli") == message
    path = write_profile(NetworkProfile(org="staging", issuer=STAGING, client_id="other"), mobe_home=tmp_path)
    assert _blocked(scenario, "--profile", str(path)) == message


@pytest.fixture
def runs(scenario, monkeypatch, tmp_path) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []
    main_globals = scenario["main"].__globals__

    def run(*args: Any) -> int:
        calls.append(args)
        return 0

    def with_deadline(seconds: int, body) -> int:
        calls.append(("deadline", seconds))
        return body()

    monkeypatch.setitem(main_globals, "_run", run)
    monkeypatch.setitem(main_globals, "_with_deadline", with_deadline)
    for name in ("MOBE_TAILCAT_BINARY", "MOBE_TAILCAT_LABRELAY"):
        monkeypatch.setenv(name, sys.executable)
    return calls


def test_default_mode_runs_loopback_with_the_overall_deadline(scenario, runs, capsys) -> None:
    assert scenario["main"]([]) == 0
    assert runs == [("deadline", 300), (sys.executable, sys.executable)]
    assert capsys.readouterr().out == ""


def test_default_mode_without_fixtures_stays_blocked(scenario, runs, monkeypatch, capsys) -> None:
    monkeypatch.delenv("MOBE_TAILCAT_LABRELAY")
    assert scenario["main"]([]) == 3
    assert capsys.readouterr().out.strip() == LOOPBACK_BLOCKED
    assert runs == []


def test_client_mismatch_blocks_before_fixtures_daemons_or_login(scenario, runs, monkeypatch, capsys) -> None:
    monkeypatch.delenv("MOBE_TAILCAT_BINARY")
    assert scenario["main"](["--issuer", STAGING, "--client-id", "hyprial-cli"]) == 3
    assert capsys.readouterr().out.strip() == (
        "RESULT BLOCKED E2E-025 tailcat-org-invite-join: "
        "login client must be the org join proof client mobe (KP-272)"
    )
    assert runs == []


def test_matching_client_runs_staging_on_the_attended_terminal(scenario, runs, monkeypatch) -> None:
    terminal = io.StringIO()
    opened: list[tuple[Any, ...]] = []

    def tty(*args: Any, **kwargs: Any) -> io.StringIO:
        opened.append((*args, kwargs))
        return terminal

    monkeypatch.setitem(scenario["main"].__globals__, "open", tty)
    assert scenario["main"](["--issuer", STAGING]) == 0
    assert opened == [("/dev/tty", "w", {"encoding": "utf-8"})]
    profile = NetworkProfile(org="e2e-025", issuer=STAGING, client_id="mobe")
    assert runs == [("deadline", 300 + 2 * 720), (sys.executable, sys.executable, (profile, terminal))]


def test_staging_without_a_terminal_is_blocked(scenario, runs, monkeypatch, capsys) -> None:
    def no_tty(*args: Any, **kwargs: Any) -> None:
        raise OSError("no terminal")

    monkeypatch.setitem(scenario["main"].__globals__, "open", no_tty)
    assert scenario["main"](["--issuer", STAGING]) == 3
    assert capsys.readouterr().out.strip() == (
        "RESULT BLOCKED E2E-025 tailcat-org-invite-join: staging login requires an attended terminal"
    )
    assert runs == []


FAKE_LOGIN = """\
import json
import os
import sys
from pathlib import Path

Path(os.environ["HOME"], "login-call.json").write_text(json.dumps(
    {
        "argv": sys.argv[1:],
        "home": os.environ["HOME"],
        "owner": os.environ.get("MOBE_OWNER"),
        "forwarding": os.environ.get("MOBE_FORWARDING"),
        "node_id": os.environ.get("MOBE_NODE_ID"),
    }
))
sys.stderr.write(json.dumps({"event": "progress", "token": TOKEN}) + "\\n")
sys.stderr.write(json.dumps({"event": "device", "verificationUri": URI, "userCode": "ABCD-EFGH"}) + "\\n")
print(json.dumps(RESULT))
"""


def _fake_login(tmp_path: Path, result: dict[str, Any]) -> Path:
    executable = tmp_path / "fake-mobe"
    body = (
        FAKE_LOGIN.replace("TOKEN", repr(TOKEN_MARKER))
        .replace("URI", repr(f"{STAGING}/device"))
        .replace("RESULT", repr(result))
    )
    executable.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    executable.chmod(0o700)
    return executable


def _login(scenario, monkeypatch, tmp_path, *, result, identity_view):
    root = tmp_path / "role"
    (root / "state").mkdir(parents=True)
    daemon = scenario["IsolatedDaemon"](_fake_login(tmp_path, result), root, "a")
    monkeypatch.setitem(
        scenario["_staging_login"].__globals__, "read_onboarding_identity", lambda home: identity_view,
    )
    terminal = io.StringIO()
    profile = NetworkProfile(org="e2e-025", issuer=STAGING, client_id="mobe")
    owner = scenario["_staging_login"](daemon, profile, "/opt/tailcat", terminal)
    return owner, daemon, terminal, profile


def _receipt(**identity: Any) -> dict[str, Any]:
    return {"ok": True, "identity": {"committed": True, "issuer": STAGING, **identity}}


def _view(**overrides: Any) -> tuple[Any, Any, Any]:
    values = {
        "snapshot": SimpleNamespace(owner="staging-owner", issuer=STAGING, user_id="ou_staging"),
        "device": SimpleNamespace(owner="staging-owner", device_id="device-a"),
        "subject": SimpleNamespace(user_id="ou_staging"),
        **overrides,
    }
    return values["snapshot"], values["device"], values["subject"]


def test_staging_login_shows_only_the_challenge_and_adopts_the_identity(
    scenario, monkeypatch, tmp_path,
) -> None:
    owner, daemon, terminal, profile = _login(
        scenario, monkeypatch, tmp_path, result=_receipt(), identity_view=_view(),
    )
    assert terminal.getvalue() == f"Open {STAGING}/device\nEnter code ABCD-EFGH\n"
    assert TOKEN_MARKER not in terminal.getvalue()
    call = json.loads((daemon.root / "login-call.json").read_text(encoding="utf-8"))
    assert {key: call[key] for key in ("argv", "home", "owner")} == {
        "argv": ["login", "--no-open", "--json"],
        "home": str(daemon.root),
        "owner": None,
    }
    assert read_profile(daemon.root / "home" / "profile.json") == profile
    assert owner == "staging-owner"
    assert daemon.node_id == "device-a"
    assert {key: daemon.env[key] for key in ("MOBE_OWNER", "MOBE_USER_ID", "MOBE_NODE_ID")} == {
        "MOBE_OWNER": "staging-owner", "MOBE_USER_ID": "ou_staging", "MOBE_NODE_ID": "device-a",
    }


def test_staging_login_disables_forwarding_and_uses_device_shaped_node_id(
    scenario, monkeypatch, tmp_path,
) -> None:
    root = tmp_path / "role"
    (root / "state").mkdir(parents=True)
    listen = scenario["free_tcp_endpoint"]()
    daemon = scenario["IsolatedDaemon"](
        _fake_login(tmp_path, _receipt()),
        root,
        "a",
        listen=listen,
        tailcat_forwarding=True,
    )
    observed_at_challenge: list[str] = []
    observed_before_adopt: list[str] = []

    class _RecordingTerminal(io.StringIO):
        def write(self, s: str) -> int:
            observed_at_challenge.append(daemon.node_id)
            return super().write(s)

    def fake_read_identity(_home: Path) -> tuple[Any, Any, Any]:
        observed_before_adopt.append(daemon.node_id)
        return _view()

    monkeypatch.setitem(
        scenario["_staging_login"].__globals__,
        "read_onboarding_identity",
        fake_read_identity,
    )
    terminal = _RecordingTerminal()
    profile = NetworkProfile(org="e2e-025", issuer=STAGING, client_id="mobe")

    owner = scenario["_staging_login"](daemon, profile, "/opt/tailcat", terminal)

    call = json.loads((daemon.root / "login-call.json").read_text(encoding="utf-8"))
    assert call["forwarding"] == "off"
    node_id = call["node_id"]
    assert isinstance(node_id, str)
    assert 8 <= len(node_id) <= 200
    assert DEVICE_ID_RE.fullmatch(node_id) is not None
    assert observed_at_challenge and set(observed_at_challenge) == {node_id}
    assert observed_before_adopt == [node_id]
    assert owner == "staging-owner"
    assert daemon.node_id == "device-a"
    assert daemon.env["MOBE_NODE_ID"] == "device-a"


@pytest.mark.parametrize(
    ("result", "view"),
    [
        ({"ok": True, "identity": None}, _view()),
        (_receipt(committed=False), _view()),
        (_receipt(issuer="https://other.example"), _view()),
        (_receipt(), _view(snapshot=SimpleNamespace(owner="staging-owner", issuer="https://other.example", user_id="ou"))),
        (_receipt(), _view(device=None)),
        (_receipt(), _view(subject=None)),
        (_receipt(), _view(device=SimpleNamespace(owner="someone-else", device_id="device-a"))),
    ],
)
def test_staging_login_requires_receipt_and_committed_identity_to_agree(
    scenario, monkeypatch, tmp_path, result, view,
) -> None:
    with pytest.raises(AssertionError, match=r"^login receipt and committed identity disagree$"):
        _login(scenario, monkeypatch, tmp_path, result=result, identity_view=view)


def test_failed_staging_login_reports_only_a_public_label(scenario, monkeypatch, tmp_path) -> None:
    with pytest.raises(AssertionError) as failed:
        _login(
            scenario, monkeypatch, tmp_path,
            result={"ok": False, "code": TOKEN_MARKER}, identity_view=_view(),
        )
    assert type(failed.value) is scenario["ScenarioFailure"]
    assert str(failed.value) == "login: auth.login.begin: unclassified failure"
