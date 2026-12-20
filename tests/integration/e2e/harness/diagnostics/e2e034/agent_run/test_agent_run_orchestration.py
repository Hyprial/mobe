"""Offline tests for canonical F2 §5 S7..S10 segments and the private GUI browser bridge.

Decision record (F2 §5 agent-run CI S7..S10 & private browser bridge, 2026-12-14):
- Covers S7 (three approved accounts across five distinct devices: two pairs
  plus a fifth distinct account), S8 (mode=build shared GUI), S9
  (mode=live-source shared GUI), and S10 (legacy-pending replacement, BLOCKED
  code=PRE_REGISTRY_FIXTURE_MISSING yielding overall rc=3 unless any leg FAILs).
- Verifies exact 6-key private stdin payload (mode, authorityLaunchUrl,
  joinerLaunchUrl, orgName, orgId, orgAddress), strictly 1-line JSON stdout
  parsing, allowlisted scrubbed child environments, loopback/0600 handoff
  validation, --live-source flag wiring, owned process-group timeout teardown,
  independent Python durable membership and baseline-preservation checks, and
  stop-run latch propagation with zero leaked secrets or URLs.
"""

from __future__ import annotations

import base64
import json
import os
import runpy
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.configuration.network_profile import NetworkProfile
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
    _apply_env,
    _identity,
    _stub_default_lifecycle,
    _valid_env,
)

ROOT = Path(__file__).resolve().parents[7]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
AGENT_RUN = ROOT / "contract/e2e/_org_network_membership_agent_run.py"
STAGING = "https://auth-staging.example.test"


def _make_v2_address(org_id: str, issuer: str = STAGING) -> str:
    body = json.dumps(
        {
            "authorityServerPublic": "nodekey:" + "ab" * 32,
            "issuer": issuer,
            "mailboxId": "mbx-test-01",
            "orgId": org_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "mobe-org:v2:" + base64.urlsafe_b64encode(body).rstrip(b"=").decode("ascii")


def _write_fake_mobe_gui(path: Path, *, port_base: int = 41200) -> None:
    script = "\n".join(
        [
            f"#!{sys.executable}",
            "import json, os, pathlib, sys",
            "argv = sys.argv[1:]",
            "assert argv[:6] == ['gui', '--no-open', '--json', '--port', '0', '--stdin-stop'], argv",
            "live = '--live-source' in argv",
            "home = pathlib.Path(os.environ['MOBE_HOME'])",
            "handoff = home / 'state' / 'gui' / 'launch.url'",
            "handoff.parent.mkdir(parents=True, exist_ok=True)",
            f"port = {port_base} + (1 if home.parent.name.endswith('-auth') else 2) + (10 if live else 0)",
            "token = f'grant-secret-{port}'",
            "url = f'http://127.0.0.1:{port}/'",
            "handoff.write_text(f'{url}#grant={token}\\n', encoding='utf-8')",
            "os.chmod(handoff, 0o600)",
            "rec = {",
            "  'ok': True, 'record_version': 1, 'url': url, 'port': port,",
            "  'handoff_path': str(handoff), 'backend_driver': 'daemon',",
            "  'live_source': live, 'frontend_pid': os.getpid(),",
            "  'backend_pid': None, 'backend_endpoint': '',",
            "}",
            "sys.stdout.write(json.dumps(rec) + '\\n')",
            "sys.stdout.flush()",
            "sys.stdin.readline()",
            "raise SystemExit(0)",
        ]
    )
    path.write_text(script + "\n", encoding="utf-8")
    path.chmod(0o700)


def test_s7_five_home_three_account_proves_pairs_fifth_device_redaction_and_stop_latch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    agent_mod = runpy.run_path(str(AGENT_RUN))
    ag = agent_mod["run_s7"].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    stopped: list[str] = []
    started_names: list[str] = []
    default_reads: list[int] = []

    class _FakeFiveDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)

        def stop(self) -> None:
            stopped.append(self.name)

        def wait_stopped(self) -> None:
            return None

    seq = [0]

    def _fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        seq[0] += 1
        dev_id = f"d.fh{account.index:02d}{seq[0]:026x}"
        daemon.node_id = dev_id
        return _identity(account.index, f"owner-{account.index}", f"ou_{account.index}", dev_id)

    def _fake_start(daemon: Any, *_a: Any, **_k: Any) -> None:
        started_names.append(daemon.name)

    def _fake_get_default(_issuer: str, tok: str, **_k: Any) -> tuple[int, dict[str, Any] | None]:
        default_reads.append(int(tok.rsplit("-", 1)[-1]))
        return 404, None

    monkeypatch.setitem(ag, "IsolatedDaemon", _FakeFiveDaemon)
    monkeypatch.setitem(ag, "staging_login_account", _fake_login)
    monkeypatch.setitem(ag, "configure_and_start_daemon", _fake_start)
    monkeypatch.setitem(ag, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-fh-{acc.index}")
    monkeypatch.setitem(ag, "registry_get_default", _fake_get_default)

    tracker = ag["RunDefaultTracker"]()
    protected: set[str] = set(config.secret_literals())
    verdict, ev = agent_mod["run_s7"](
        tmp_path / "fh-pass",
        Path(sys.executable),
        config,
        profile,
        {"host": "127.0.0.1"},
        None,
        protected,
        default_tracker=tracker,
    )
    assert verdict.segment == "S7" and verdict.status == "PASS"
    assert ev["distinctAccountCount"] == 3 and ev["distinctDeviceCount"] == 5
    assert ev["account0PairUidMatch"] is True and ev["account0DevicesDistinct"] is True
    assert ev["account1PairUidMatch"] is True and ev["account1DevicesDistinct"] is True
    assert ev["account2DistinctFromPairs"] is True
    assert len(started_names) == 5 and len(stopped) == 5
    dumped = json.dumps(runner["redact_structure"](ev, protected))
    for secret in ("ou_0", "ou_1", "ou_2", "owner-0", "owner-1", "owner-2", "tok-fh-0", "d.fh00"):
        assert secret not in dumped

    latched = ag["RunDefaultTracker"]()
    latched.record_fatal()
    reads_before = len(default_reads)
    stopped.clear()
    started_names.clear()
    v_blocked, ev_blocked = agent_mod["run_s7"](
        tmp_path / "fh-latched",
        Path(sys.executable),
        config,
        profile,
        {"host": "127.0.0.1"},
        None,
        protected,
        default_tracker=latched,
        stopped_after="S2",
    )
    assert v_blocked.status == "BLOCKED" and v_blocked.code == "REGISTRY_UNAVAILABLE"
    assert len(default_reads) == reads_before
    assert started_names == [] and stopped == []
    assert ev_blocked["stoppedAfter"] == "S2"

    monkeypatch.setitem(
        ag,
        "staging_login_account",
        lambda d, _p, _b, acc, **_k: _identity(acc.index, f"owner-{acc.index}", f"ou_{acc.index}", "d.duplicate0000000000000000000000"),
    )
    v_fail, ev_fail = agent_mod["run_s7"](
        tmp_path / "fh-dup",
        Path(sys.executable),
        config,
        profile,
        {"host": "127.0.0.1"},
        None,
        protected,
        default_tracker=ag["RunDefaultTracker"](),
    )
    assert v_fail.status == "FAIL" and v_fail.code == "FIVE_HOME_INVARIANT_FAILED"
    assert ev_fail["distinctDeviceCount"] == 1 and len(stopped) == 5


def test_scrubbed_gui_and_browser_environments_exclude_secrets_and_owner_override(
    tmp_path: Path,
) -> None:
    agent_mod = runpy.run_path(str(AGENT_RUN))
    assert agent_mod["BROWSER_ACCEPTANCE_SCRIPT_RELPATH"] == "gui/tests/acceptance/org/staging-org-request.mjs"

    host_env = {
        "PATH": os.environ.get("PATH", "/usr/bin"),
        "MOBE_STAGING_ACCOUNTS_JSON": '{"accounts":[{"email":"secret@example.invalid","password":"pw"}]}',
        "MOBE_STAGING_IMAP_JSON": '{"password":"imap"}',
        "MOBE_STAGING_ISSUER": STAGING,
        "MOBE_PROD_ISSUER": "https://prod.example.test",
        "MOBE_OWNER": "forbidden-owner",
        "MOBE_USER_ID": "ou_forbidden",
        "MOBE_NODE_ID": "d.forbidden",
        "MOBE_ACTOR_BACKEND": "reference-abi",
        "MOBE_BROWSER_EXECUTABLE": "/opt/chromium",
        "PLAYWRIGHT_BROWSERS_PATH": "/opt/ms-playwright",
        "HTTPS_PROXY": "http://proxy.invalid:8080",
        "HARNESS_SECRET": "nope",
    }

    gui_env = agent_mod["build_gui_host_env"](tmp_path / "d-home", base_env=host_env)
    for forbidden in (
        "MOBE_OWNER", "MOBE_USER_ID", "MOBE_NODE_ID", "MOBE_STAGING_ACCOUNTS_JSON",
        "MOBE_STAGING_IMAP_JSON", "MOBE_STAGING_ISSUER", "MOBE_PROD_ISSUER",
        "HTTPS_PROXY", "HARNESS_SECRET",
    ):
        assert forbidden not in gui_env
    assert gui_env["MOBE_HOME"] == str(tmp_path / "d-home" / "home")
    assert gui_env["HARNESS_STATE_DIR"] == str(tmp_path / "d-home" / "state")
    assert gui_env["MOBE_SERVICE_AUTOINSTALL"] == "0"
    assert gui_env["MOBE_DAEMON_AUTOSTART"] == "0"
    assert gui_env["MOBE_ACTOR_BACKEND"] == "reference-abi"

    b_root = tmp_path / "browser-root"
    browser_env = agent_mod["build_browser_child_env"](b_root, base_env=host_env)
    for forbidden in (
        "MOBE_OWNER", "MOBE_USER_ID", "MOBE_NODE_ID", "MOBE_HOME",
        "MOBE_STAGING_ACCOUNTS_JSON", "MOBE_STAGING_IMAP_JSON", "MOBE_STAGING_ISSUER",
        "MOBE_PROD_ISSUER", "MOBE_ACTOR_BACKEND", "HTTPS_PROXY", "HARNESS_SECRET",
    ):
        assert forbidden not in browser_env
    assert browser_env["MOBE_BROWSER_EXECUTABLE"] == "/opt/chromium"
    assert browser_env["PLAYWRIGHT_BROWSERS_PATH"] == "/opt/ms-playwright"
    assert browser_env["HOME"] == str(b_root / "user")
    assert stat.S_IMODE((b_root / "user").stat().st_mode) == 0o700


def test_gui_host_start_stop_live_source_flag_and_handoff_validation(
    tmp_path: Path,
) -> None:
    agent_mod = runpy.run_path(str(AGENT_RUN))
    fake_mobe = tmp_path / "fake-mobe"
    _write_fake_mobe_gui(fake_mobe)

    protected: set[str] = set()
    for mode, expected_port in (("build", 41201), ("live-source", 41211)):
        d_root = tmp_path / f"{mode}-auth"
        handle = agent_mod["start_isolated_gui_host"](
            fake_mobe, SimpleNamespace(root=d_root), mode=mode, protected=protected, timeout=10.0,
        )
        try:
            assert handle.port == expected_port
            assert handle.url == f"http://127.0.0.1:{expected_port}/"
            assert handle.launch_url == f"http://127.0.0.1:{expected_port}/#grant=grant-secret-{expected_port}"
            assert f"grant-secret-{expected_port}" in protected
        finally:
            agent_mod["stop_gui_host"](handle, timeout=5.0)
        assert handle.process.returncode == 0

    d_bad = tmp_path / "bad-home"
    handoff = d_bad / "home" / "state" / "gui" / "launch.url"
    handoff.parent.mkdir(parents=True, exist_ok=True)
    handoff.write_text("http://127.0.0.1:41999/#grant=badToken123456\n", encoding="utf-8")
    handoff.chmod(0o600)
    for name, bad_rec in (
        ("non-loopback", {"ok": True, "record_version": 1, "url": "http://192.0.2.10:41999/", "port": 41999, "handoff_path": str(handoff), "backend_driver": "daemon", "live_source": False}),
        ("wrong-live-flag", {"ok": True, "record_version": 1, "url": "http://127.0.0.1:41999/", "port": 41999, "handoff_path": str(handoff), "backend_driver": "daemon", "live_source": False}),
        ("bad-driver", {"ok": True, "record_version": 1, "url": "http://127.0.0.1:41999/", "port": 41999, "handoff_path": str(handoff), "backend_driver": "contract-mock", "live_source": False}),
    ):
        bad_bin = tmp_path / f"bad-{name}"
        bad_bin.write_text(
            f"#!{sys.executable}\nimport json, sys\nsys.stdout.write({json.dumps(bad_rec)!r} + '\\n')\nsys.stdout.flush()\nsys.stdin.readline()\n",
            encoding="utf-8",
        )
        bad_bin.chmod(0o700)
        mode_arg = "live-source" if name == "wrong-live-flag" else "build"
        with pytest.raises(agent_mod["ScenarioFailure"]) as exc_info:
            agent_mod["start_isolated_gui_host"](bad_bin, SimpleNamespace(root=d_bad), mode=mode_arg, protected=protected, timeout=5.0)
        assert exc_info.value.code == "GUI_HOST_INVALID"

    handoff.chmod(0o644)
    perm_bin = tmp_path / "perm-bin"
    perm_rec = {"ok": True, "record_version": 1, "url": "http://127.0.0.1:41999/", "port": 41999, "handoff_path": str(handoff), "backend_driver": "daemon", "live_source": False}
    perm_bin.write_text(
        f"#!{sys.executable}\nimport json, sys\nsys.stdout.write({json.dumps(perm_rec)!r} + '\\n')\nsys.stdout.flush()\nsys.stdin.readline()\n",
        encoding="utf-8",
    )
    perm_bin.chmod(0o700)
    with pytest.raises(agent_mod["ScenarioFailure"]) as perm_err:
        agent_mod["start_isolated_gui_host"](perm_bin, SimpleNamespace(root=d_bad), mode="build", protected=protected, timeout=5.0)
    assert perm_err.value.code == "GUI_HOST_INVALID"


def test_browser_bridge_exact_stdin_single_line_stdout_timeout_and_stop_latch(
    tmp_path: Path,
) -> None:
    agent_mod = runpy.run_path(str(AGENT_RUN))
    org_id = "11111111-1111-4111-8111-111111111111"
    org_addr = _make_v2_address(org_id)

    payload = agent_mod["build_browser_stdin_payload"](
        mode="build",
        authority_launch_url="http://127.0.0.1:41201/#grant=auth-secret",
        joiner_launch_url="http://127.0.0.1:41202/#grant=join-secret",
        org_name="group-s8-test",
        org_id=org_id,
        org_address=org_addr,
    )
    assert tuple(payload.keys()) == ("mode", "authorityLaunchUrl", "joinerLaunchUrl", "orgName", "orgId", "orgAddress")

    with pytest.raises(agent_mod["ScenarioFailure"]):
        agent_mod["build_browser_stdin_payload"](
            mode="build",
            authority_launch_url="http://127.0.0.1:41201/#grant=same",
            joiner_launch_url="http://127.0.0.1:41201/#grant=same",
            org_name="group-s8-test",
            org_id=org_id,
            org_address=org_addr,
        )

    protected = {"auth-secret", "join-secret"}
    v_pass, ev_pass = agent_mod["parse_browser_stdout_report"](
        json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True}) + "\n",
        segment="S8", mode="build", protected=protected, exit_code=0,
    )
    assert v_pass.status == "PASS" and ev_pass["addressMatches"] is True and ev_pass["v1Rejected"] is True and ev_pass["joinedExpectedOrg"] is True

    v_incomp, _ = agent_mod["parse_browser_stdout_report"](
        json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": False, "joinedExpectedOrg": True}) + "\n",
        segment="S8", mode="build", protected=protected, exit_code=0,
    )
    assert v_incomp.status == "FAIL" and v_incomp.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_incomp.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}

    for blk_code in ("BRIDGE_INPUT_INVALID", "BROWSER_UNAVAILABLE"):
        v_blk, _ = agent_mod["parse_browser_stdout_report"](
            json.dumps({"status": "BLOCKED", "code": blk_code, "addressMatches": False, "v1Rejected": False, "joinedExpectedOrg": False}) + "\n",
            segment="S8", mode="build", protected=protected, exit_code=0,
        )
        assert v_blk.status == "BLOCKED" and v_blk.code == blk_code and not v_blk.extra

    v_nonreg, ev_nonreg = agent_mod["parse_browser_stdout_report"](
        json.dumps({"status": "FAIL", "code": "GUI_ACCEPTANCE_FAILED", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False}) + "\n",
        segment="S8", mode="build", protected=protected, exit_code=0,
    )
    assert v_nonreg.status == "FAIL" and v_nonreg.code == "GUI_ACCEPTANCE_FAILED" and not v_nonreg.extra
    assert "cleanupIncomplete" not in ev_nonreg

    v_stop, ev_stop = agent_mod["parse_browser_stdout_report"](
        json.dumps({"status": "FAIL", "code": "ORG_REGISTRY_UNAVAILABLE", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False, "stopReason": "registry_unavailable"}) + "\n",
        segment="S8", mode="build", protected=protected, exit_code=0,
    )
    assert v_stop.status == "FAIL" and v_stop.code == "ORG_REGISTRY_UNAVAILABLE"
    assert v_stop.extra == {"stopRun": True, "stopReason": "registry_unavailable"}
    assert ev_stop["cleanupIncomplete"] is True

    v_unk, ev_unk = agent_mod["parse_browser_stdout_report"](
        json.dumps({"status": "FAIL", "code": "REGISTRY_OUTCOME_UNKNOWN", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False, "stopReason": "registry_outcome_unknown"}) + "\n",
        segment="S8", mode="build", protected=protected, exit_code=0,
    )
    assert v_unk.status == "FAIL" and v_unk.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_unk.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
    assert ev_unk["cleanupIncomplete"] is True

    for invalid_stdout in (
        "",
        "not json\n",
        json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True}) + "\nextra\n",
        json.dumps({"status": "PASS", "code": "SHOULD_NOT_EXIST", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True}) + "\n",
        json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True, "stopReason": "registry_unavailable"}) + "\n",
        json.dumps({"status": "BLOCKED", "code": "CHROMIUM_UNAVAILABLE", "addressMatches": False, "v1Rejected": False, "joinedExpectedOrg": False}) + "\n",
        json.dumps({"status": "BLOCKED", "code": "BROWSER_UNAVAILABLE", "addressMatches": False, "v1Rejected": False, "joinedExpectedOrg": False, "stopReason": "registry_unavailable"}) + "\n",
        json.dumps({"status": "FAIL", "code": "UNLISTED_CODE", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False}) + "\n",
        json.dumps({"status": "FAIL", "code": "GUI_ACCEPTANCE_FAILED", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False, "stopReason": "registry_unavailable"}) + "\n",
        json.dumps({"status": "FAIL", "code": "ORG_REGISTRY_UNAVAILABLE", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False, "stopReason": "registry_outcome_unknown"}) + "\n",
        json.dumps({"status": "FAIL", "code": "GUI_ACCEPTANCE_FAILED", "extraField": "raw", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False}) + "\n",
        json.dumps({"status": "FAIL", "code": "GUI_ACCEPTANCE_FAILED", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": False, "stopReason": "arbitrary"}) + "\n",
    ):
        v_bad, ev_bad = agent_mod["parse_browser_stdout_report"](
            invalid_stdout, segment="S8", mode="build", protected=protected, exit_code=0,
        )
        assert v_bad.status == "FAIL" and v_bad.code == "REGISTRY_OUTCOME_UNKNOWN"
        assert v_bad.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
        assert ev_bad["cleanupIncomplete"] is True

    noisy_stderr = tmp_path / "noisy-stderr-browser.py"
    noisy_stderr.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, sys",
                "_ = sys.stdin.read()",
                "sys.stderr.write('RAW-STDERR-NOISE-UNACCEPTED-999\\n')",
                "sys.stdout.write(json.dumps({'status': 'FAIL', 'code': 'GUI_ACCEPTANCE_FAILED', 'addressMatches': True, 'v1Rejected': True, 'joinedExpectedOrg': False}) + '\\n')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    noisy_stderr.chmod(0o700)
    v_noise, ev_noise = agent_mod["invoke_browser_acceptance"](
        noisy_stderr,
        segment="S8",
        stdin_payload=payload,
        browser_root=tmp_path / "b-noise",
        protected=protected,
        command_prefix=(sys.executable,),
    )
    assert v_noise.status == "FAIL" and v_noise.code == "GUI_ACCEPTANCE_FAILED"
    assert "RAW-STDERR-NOISE-UNACCEPTED-999" not in json.dumps(ev_noise)
    assert "RAW-STDERR-NOISE-UNACCEPTED-999" not in v_noise.detail

    v_missing, ev_missing = agent_mod["invoke_browser_acceptance"](
        tmp_path / "missing-script.mjs",
        segment="S8",
        stdin_payload=payload,
        browser_root=tmp_path / "b-missing",
        protected=protected,
    )
    assert v_missing.status == "BLOCKED" and v_missing.code == "BROWSER_RUNNER_UNAVAILABLE"
    assert not v_missing.extra and ev_missing["verdict"] == "BLOCKED"

    hanging = tmp_path / "hanging-browser.py"
    hanging.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n", encoding="utf-8")
    hanging.chmod(0o700)
    tracker = agent_mod["RunDefaultTracker"]()
    v_to, ev_to = agent_mod["invoke_browser_acceptance"](
        hanging,
        segment="S8",
        stdin_payload=payload,
        browser_root=tmp_path / "b-timeout",
        protected=protected,
        timeout=0.3,
        command_prefix=(sys.executable,),
        default_tracker=tracker,
    )
    assert v_to.status == "FAIL" and v_to.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_to.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
    assert ev_to["browserTimeout"] is True and tracker.fatal_triggered is True


@pytest.mark.parametrize(
    ("segment", "mode", "fn_name"),
    [("S8", "build", "run_s8"), ("S9", "live-source", "run_s9")],
)
def test_s8_build_and_s9_live_source_full_flow_durable_checks_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    segment: str,
    mode: str,
    fn_name: str,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    agent_mod = runpy.run_path(str(AGENT_RUN))
    ag = agent_mod[fn_name].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    fake_mobe = tmp_path / "fake-mobe-gui"
    _write_fake_mobe_gui(fake_mobe, port_base=42100)
    org_id = "22222222-2222-4222-8222-222222222222"
    base_auth_id = "33333333-3333-4333-8333-333333333333"
    base_join_id = "44444444-4444-4444-8444-444444444444"
    org_addr = _make_v2_address(org_id)

    state: dict[str, Any] = {
        "auth_orgs": [{"org": "pre-auth", "spaceId": base_auth_id}],
        "join_orgs": [{"org": "pre-join", "spaceId": base_join_id}],
        "auth_members": [],
        "cleaned_orgs": [],
        "stopped": [],
    }
    captured_stdin: dict[str, Any] = {}

    class _FakeGuiDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            tn_file = self.root / "home" / "tailnet" / "membership.json"
            tn_file.parent.mkdir(parents=True, exist_ok=True)
            base_tid = base_auth_id if name.endswith("-auth") else base_join_id
            tn_file.write_text(json.dumps({"tailnets": {base_tid: {"role": "authority", "members": {}}}}), encoding="utf-8")

        def ps(self) -> dict[str, Any]:
            return {"forwarding": {"slots": {"assigned": []}, "peers": []}}

        def stop(self) -> None:
            state["stopped"].append(self.name)

        def wait_stopped(self) -> None:
            return None

    def _fake_create_org(daemon: Any, org_name: str, *, protected: set[str], **_k: Any) -> tuple[str, str]:
        protected.update({org_id, org_addr})
        state["auth_orgs"].append({"org": org_name, "spaceId": org_id})
        tn_file = daemon.root / "home" / "tailnet" / "membership.json"
        store = json.loads(tn_file.read_text(encoding="utf-8"))
        store["tailnets"][org_id] = {"role": "authority", "members": {}}
        tn_file.write_text(json.dumps(store), encoding="utf-8")
        return org_id, org_addr

    def _fake_rpc(daemon: Any, method: str, params: dict[str, Any], **_k: Any) -> dict[str, Any]:
        if method == "org.list":
            rows = state["auth_orgs"] if daemon.name.endswith("-auth") else state["join_orgs"]
            return {"orgs": list(rows)}
        if method == "orgfs.members":
            assert params == {"spaceId": org_id}
            return {"members": list(state["auth_members"])}
        return {"ok": True}

    join_home_box: list[Path] = []
    fake_node_script = tmp_path / "staging-org-request.mjs"
    capture_file = tmp_path / "captured-stdin.json"
    fake_node_script.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, os, pathlib, sys",
                "assert 'MOBE_STAGING_ACCOUNTS_JSON' not in os.environ",
                "assert 'MOBE_OWNER' not in os.environ",
                "req = json.loads(sys.stdin.read())",
                f"pathlib.Path({str(capture_file)!r}).write_text(json.dumps(req), encoding='utf-8')",
                "sys.stdout.write(json.dumps({'status': 'PASS', 'addressMatches': True, 'v1Rejected': True, 'joinedExpectedOrg': True}) + '\\n')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    fake_node_script.chmod(0o700)

    orig_invoke = ag["invoke_browser_acceptance"]

    def _wrapped_invoke(*args: Any, **kwargs: Any) -> tuple[Any, dict[str, Any]]:
        kwargs["command_prefix"] = (sys.executable,)
        res = orig_invoke(*args, **kwargs)
        state["join_orgs"].append({"org": "joined-org", "spaceId": org_id})
        state["auth_members"].append({"user": "user:owner-1"})
        tn_file = join_home_box[0] / "home" / "tailnet" / "membership.json"
        store = json.loads(tn_file.read_text(encoding="utf-8"))
        store["tailnets"][org_id] = {"role": "member", "members": {}}
        tn_file.write_text(json.dumps(store), encoding="utf-8")
        return res

    def _fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        if daemon.name.endswith("-join"):
            join_home_box.append(daemon.root)
        dev_id = f"d.gui{account.index:02d}00000000000000000000000001"
        daemon.node_id = dev_id
        return _identity(account.index, f"owner-{account.index}", f"ou_{account.index}", dev_id)

    def _fake_cleanup(daemon: Any, name: str, **_k: Any) -> None:
        state["cleaned_orgs"].append(name)
        state["auth_orgs"] = [r for r in state["auth_orgs"] if r.get("spaceId") != org_id]
        tn_file = daemon.root / "home" / "tailnet" / "membership.json"
        store = json.loads(tn_file.read_text(encoding="utf-8"))
        if org_id in store.get("tailnets", {}):
            store["tailnets"][org_id]["closed"] = True
        tn_file.write_text(json.dumps(store), encoding="utf-8")

    monkeypatch.setitem(ag, "IsolatedDaemon", _FakeGuiDaemon)
    monkeypatch.setitem(ag, "staging_login_account", _fake_login)
    monkeypatch.setitem(ag, "configure_and_start_daemon", lambda *_a, **_k: None)
    monkeypatch.setitem(ag, "create_accepting_root_org", _fake_create_org)
    monkeypatch.setitem(ag, "daemon_request", _fake_rpc)
    monkeypatch.setitem(ag["capture_home_baseline"].__globals__, "daemon_request", _fake_rpc)
    monkeypatch.setitem(ag, "cleanup_org_on_authority", _fake_cleanup)
    monkeypatch.setitem(ag, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-gui-{acc.index}")
    monkeypatch.setitem(ag, "registry_get_default", lambda *_a, **_k: (404, None))
    monkeypatch.setitem(ag, "invoke_browser_acceptance", _wrapped_invoke)
    monkeypatch.setitem(ag, "REPO_ROOT", tmp_path)
    monkeypatch.setitem(ag, "BROWSER_ACCEPTANCE_SCRIPT_RELPATH", fake_node_script.name)

    protected: set[str] = set(config.secret_literals())
    verdict, ev = agent_mod[fn_name](
        tmp_path / f"run-{mode}",
        fake_mobe,
        config,
        profile,
        {"host": "127.0.0.1"},
        None,
        protected,
        default_tracker=ag["RunDefaultTracker"](),
    )
    assert verdict.segment == segment and verdict.status == "PASS"
    assert ev["mode"] == mode and ev["durableMembershipVerified"] is True
    assert ev["authorityPostDeleteRestored"] is True
    assert ev["joinerNetworkDelta"]["addedNetworkCount"] == 1
    assert ev["joinerNetworkSet"]["networkSetUnchanged"] is True
    assert ev["authorityNetworkSet"]["networkSetUnchanged"] is True
    assert len(state["cleaned_orgs"]) == 1
    assert set(state["stopped"]) == {f"{segment.lower()}-auth", f"{segment.lower()}-join"}

    captured_stdin.update(json.loads(capture_file.read_text(encoding="utf-8")))
    assert tuple(captured_stdin.keys()) == ("mode", "authorityLaunchUrl", "joinerLaunchUrl", "orgName", "orgId", "orgAddress")
    assert captured_stdin["mode"] == mode
    assert captured_stdin["authorityLaunchUrl"] != captured_stdin["joinerLaunchUrl"]
    assert captured_stdin["orgId"] == org_id and captured_stdin["orgAddress"] == org_addr

    dumped = json.dumps(ev)
    for leaked in (org_id, org_addr, base_auth_id, base_join_id, "grant-secret-", "127.0.0.1:421", "tok-gui-"):
        assert leaked not in dumped

    state["auth_orgs"] = [{"org": "pre-auth", "spaceId": base_auth_id}]
    state["join_orgs"] = [{"org": "pre-join", "spaceId": base_join_id}]
    state["auth_members"].clear()

    def _no_member_invoke(*args: Any, **kwargs: Any) -> tuple[Any, dict[str, Any]]:
        kwargs["command_prefix"] = (sys.executable,)
        res = orig_invoke(*args, **kwargs)
        state["join_orgs"].append({"org": "joined-org", "spaceId": org_id})
        return res

    monkeypatch.setitem(ag, "invoke_browser_acceptance", _no_member_invoke)
    v_fail_durable, _ = agent_mod[fn_name](
        tmp_path / f"run-{mode}-fail-durable",
        fake_mobe,
        config,
        profile,
        {"host": "127.0.0.1"},
        None,
        protected,
        default_tracker=ag["RunDefaultTracker"](),
    )
    assert v_fail_durable.status == "FAIL" and v_fail_durable.code == "DURABLE_MEMBERSHIP_MISSING"

    state["auth_orgs"] = [{"org": "pre-auth", "spaceId": base_auth_id}]
    state["join_orgs"] = [{"org": "pre-join", "spaceId": base_join_id}]
    state["auth_members"].clear()

    def _mutated_baseline_invoke(*args: Any, **kwargs: Any) -> tuple[Any, dict[str, Any]]:
        kwargs["command_prefix"] = (sys.executable,)
        res = orig_invoke(*args, **kwargs)
        state["join_orgs"] = [{"org": "joined-org", "spaceId": org_id}]
        state["auth_members"].append({"user": "user:owner-1"})
        return res

    monkeypatch.setitem(ag, "invoke_browser_acceptance", _mutated_baseline_invoke)
    v_fail_base, _ = agent_mod[fn_name](
        tmp_path / f"run-{mode}-fail-baseline",
        fake_mobe,
        config,
        profile,
        {"host": "127.0.0.1"},
        None,
        protected,
        default_tracker=ag["RunDefaultTracker"](),
    )
    assert v_fail_base.status == "FAIL" and v_fail_base.code == "BASELINE_STATE_CHANGED"


def test_s10_pre_registry_fixture_missing_returns_rc3_and_earlier_stop_blocks_s7_to_s10(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = runpy.run_path(str(RUNNER))
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    _stub_default_lifecycle(runner, monkeypatch)
    main_globals = runner["main"].__globals__
    SegmentVerdict = runner["SegmentVerdict"]

    monkeypatch.setitem(main_globals, "_git_sha", lambda: "0" * 40)
    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)
    for key, seg in (
        ("_run_s2", "S2"), ("_run_s1", "S1"), ("_run_s3", "S3"), ("_run_s4", "S4"),
        ("_run_s5", "S5"), ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"),
    ):
        monkeypatch.setitem(main_globals, key, lambda *_a, _s=seg, **_k: (SegmentVerdict(_s, "PASS"), {"verdict": "PASS"}))

    rc = runner["main"]([])
    assert rc == 3
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT ")]
    expected_public_order = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10")
    assert [line.split()[1] for line in lines] == list(expected_public_order)
    assert lines[9].startswith("RESULT S10 BLOCKED step=precondition item=pre-registry-fixture code=PRE_REGISTRY_FIXTURE_MISSING ")

    called_after_s8: list[str] = []
    monkeypatch.setitem(
        main_globals,
        "_run_s8",
        lambda *_a, **_k: (
            SegmentVerdict("S8", "FAIL", step="agent-run-gui", item="gui.build", code="ORG_REGISTRY_UNAVAILABLE", extra={"stopRun": True, "stopReason": "registry_unavailable"}),
            {"verdict": "FAIL", "code": "ORG_REGISTRY_UNAVAILABLE", "stopRun": True, "stopReason": "registry_unavailable"},
        ),
    )
    monkeypatch.setitem(
        main_globals,
        "_run_s9",
        lambda *_a, **_k: (called_after_s8.append("S9") or SegmentVerdict("S9", "PASS"), {"verdict": "PASS"}),
    )
    rc_stop = runner["main"]([])
    assert rc_stop == 1
    assert called_after_s8 == []
    stop_lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT ")]
    assert [line.split()[1] for line in stop_lines] == list(expected_public_order)
    assert stop_lines[7].startswith("RESULT S8 FAIL ")
    assert stop_lines[8].startswith("RESULT S9 BLOCKED ") and "stopped-after=S8" in stop_lines[8]
    assert stop_lines[9].startswith("RESULT S10 BLOCKED ") and "stopped-after=S8" in stop_lines[9]


def test_execute_staging_scrubs_accounts_json_before_labrelay_and_isolated_daemon_and_restores_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = runpy.run_path(str(RUNNER))
    agent_mod = runpy.run_path(str(AGENT_RUN))
    env = _valid_env(tmp_path)
    original_accounts_json = env["MOBE_STAGING_ACCOUNTS_JSON"]
    _apply_env(monkeypatch, env, tmp_path)
    _stub_default_lifecycle(runner, monkeypatch)
    main_globals = runner["main"].__globals__
    SegmentVerdict = runner["SegmentVerdict"]
    IsolatedDaemon = agent_mod["IsolatedDaemon"]

    observed: dict[str, bool] = {}

    def _start_labrelay(_binary: str) -> tuple[object, dict[str, Any]]:
        observed["labrelaySawAccountsEnv"] = "MOBE_STAGING_ACCOUNTS_JSON" in os.environ
        return object(), {"host": "127.0.0.1"}

    def _inspect_child_envs(root: Path, executable: Path, config: Any, *_rest: Any, **_kw: Any) -> tuple[Any, dict[str, Any]]:
        assert len(config.accounts) == 3
        daemon = IsolatedDaemon(executable, root / "env-probe", "env-probe", tailcat_forwarding=True)
        observed["daemonEnvHasAccounts"] = "MOBE_STAGING_ACCOUNTS_JSON" in daemon.env
        observed["guiEnvHasAccounts"] = "MOBE_STAGING_ACCOUNTS_JSON" in agent_mod["build_gui_host_env"](root / "env-probe")
        observed["browserEnvHasAccounts"] = "MOBE_STAGING_ACCOUNTS_JSON" in agent_mod["build_browser_child_env"](root / "b-probe")
        observed["osEnvHasAccountsInsideSegment"] = "MOBE_STAGING_ACCOUNTS_JSON" in os.environ
        return SegmentVerdict("S2", "PASS"), {"verdict": "PASS"}

    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", _start_labrelay)
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)
    monkeypatch.setitem(main_globals, "_run_s2", _inspect_child_envs)
    for key, seg in (
        ("_run_s1", "S1"), ("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"),
        ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"),
    ):
        monkeypatch.setitem(main_globals, key, lambda *_a, _s=seg, **_k: (SegmentVerdict(_s, "PASS"), {"verdict": "PASS"}))

    rc = runner["main"]([])
    assert rc == 3
    _ = capsys.readouterr()
    assert observed == {
        "labrelaySawAccountsEnv": False,
        "daemonEnvHasAccounts": False,
        "guiEnvHasAccounts": False,
        "browserEnvHasAccounts": False,
        "osEnvHasAccountsInsideSegment": False,
    }
    assert os.environ.get("MOBE_STAGING_ACCOUNTS_JSON") == original_accounts_json

    def _boom_labrelay(_binary: str) -> tuple[object, dict[str, Any]]:
        assert "MOBE_STAGING_ACCOUNTS_JSON" not in os.environ
        raise RuntimeError("synthetic-labrelay-boom")

    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", _boom_labrelay)
    rc_err = runner["main"]([])
    assert rc_err == 1
    _ = capsys.readouterr()
    assert os.environ.get("MOBE_STAGING_ACCOUNTS_JSON") == original_accounts_json
