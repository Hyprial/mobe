"""Red-first offline hardening tests for F2 §5 custody review follow-up.

Decision record (F2 Python custody review, 2026-12-14):
- Verifies strict explicit allowlist in build_browser_child_env excluding
  unrelated credential keys and Node/loader injection hooks while preserving
  PLAYWRIGHT_BROWSERS_PATH and MOBE_BROWSER_EXECUTABLE.
- Verifies parse_browser_stdout_report and invoke_browser_acceptance enforce
  zero child exit code, single-line non-blank JSON with no duplicate keys,
  no explicit null optional fields, PASS-with-false-boolean as protocol
  violation (REGISTRY_OUTCOME_UNKNOWN + stopRun), and zero registry cleanup
  reentry after crashed or invalid browser capture.
- Verifies start_isolated_gui_host requires ok=True, record_version=1,
  explicit boolean live_source matching mode, loopback HTTP URL with no
  userinfo, exact launch.url #grant=<token> shape matching source.py,
  distinct authority/joiner origins, ScenarioTimeout local teardown during
  GUI startup and browser capture, and owned-descendant PGID cleanup even
  after a child group leader has already exited.
- Verifies post-delete authority baseline restoration in S8/S9 (org.list and
  tailnet/membership.json returning to pre-segment baselines) and S7
  three-account precondition checks.
"""

from __future__ import annotations

import json
import os
import runpy
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.configuration.network_profile import NetworkProfile
from tests.integration.e2e.harness.diagnostics.e2e034.agent_run.test_agent_run_orchestration import (
    _make_v2_address,
    _write_fake_mobe_gui,
)
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
    _apply_env,
    _identity,
    _valid_env,
)

ROOT = Path(__file__).resolve().parents[7]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
AGENT_RUN = ROOT / "contract/e2e/_org_network_membership_agent_run.py"
STAGING = "https://auth-staging.example.test"


def test_browser_child_env_uses_explicit_allowlist_and_excludes_creds_and_node_hooks(
    tmp_path: Path,
) -> None:
    agent_mod = runpy.run_path(str(AGENT_RUN))
    synth_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "DISPLAY": ":99",
        "WAYLAND_DISPLAY": "wayland-0",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "MOBE_BROWSER_EXECUTABLE": "/opt/test-browser/chromium",
        "PLAYWRIGHT_BROWSERS_PATH": "/opt/workflow-playwright",
        "AWS_SECRET_ACCESS_KEY": "synth-aws-secret",
        "GITHUB_TOKEN": "ghs_synth_token",
        "OPENAI_API_KEY": "sk-synth-openai",
        "DATABASE_URL": "postgres://synth:pw@localhost/db",
        "NODE_OPTIONS": "--require /tmp/inject.js",
        "NODE_EXTRA_CA_CERTS": "/tmp/custom-ca.pem",
        "NODE_PATH": "/tmp/injected-modules",
        "NODE_TLS_REJECT_UNAUTHORIZED": "0",
        "NPM_CONFIG_REGISTRY": "https://evil.invalid",
        "npm_config_userconfig": "/tmp/evil.npmrc",
        "LD_PRELOAD": "/tmp/evil.so",
        "DYLD_INSERT_LIBRARIES": "/tmp/evil.dylib",
        "MOBE_STAGING_ACCOUNTS_JSON": '{"accounts":[]}',
        "MOBE_OWNER": "forbidden-owner",
        "UNRELATED_CUSTOM_SECRET": "must-not-propagate",
    }
    b_root = tmp_path / "b-allow"
    env = agent_mod["build_browser_child_env"](b_root, base_env=synth_env)
    assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin"
    assert env["LANG"] == "C.UTF-8"
    assert env["TZ"] == "UTC"
    assert env["MOBE_BROWSER_EXECUTABLE"] == "/opt/test-browser/chromium"
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == "/opt/workflow-playwright"
    assert env["NO_PROXY"] == "127.0.0.1,localhost,::1"
    assert env["XDG_RUNTIME_DIR"] == str(b_root / "xdg-runtime")
    assert (b_root / "xdg-runtime").is_dir()
    assert (b_root / "xdg-runtime").stat().st_mode & 0o777 == 0o700
    for excluded in (
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "DBUS_SESSION_BUS_ADDRESS",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "DATABASE_URL",
        "NODE_OPTIONS",
        "NODE_EXTRA_CA_CERTS",
        "NODE_PATH",
        "NODE_TLS_REJECT_UNAUTHORIZED",
        "NPM_CONFIG_REGISTRY",
        "npm_config_userconfig",
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
        "MOBE_STAGING_ACCOUNTS_JSON",
        "MOBE_OWNER",
        "UNRELATED_CUSTOM_SECRET",
    ):
        assert excluded not in env, f"{excluded} leaked into browser child env"


def test_browser_bridge_rejects_nonzero_exit_blank_lines_nulls_dupes_and_pass_false_bools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    agent_mod = runpy.run_path(str(AGENT_RUN))
    org_id = "11111111-1111-4111-8111-111111111111"
    payload = agent_mod["build_browser_stdin_payload"](
        mode="build",
        authority_launch_url="http://127.0.0.1:41201/#grant=authGrantToken0123456789",
        joiner_launch_url="http://127.0.0.1:41202/#grant=joinGrantToken0123456789",
        org_name="group-s8-strict",
        org_id=org_id,
        org_address=_make_v2_address(org_id),
    )
    protected: set[str] = set()

    for label, raw_stdout, rc in (
        ("nonzero-exit-valid-pass", json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True}) + "\n", 1),
        ("nonzero-exit-valid-blocked", json.dumps({"status": "BLOCKED", "code": "BROWSER_UNAVAILABLE", "addressMatches": False, "v1Rejected": False, "joinedExpectedOrg": False}) + "\n", 2),
        ("extra-trailing-blank-line", json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True}) + "\n\n", 0),
        ("extra-leading-blank-line", "\n" + json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": True, "joinedExpectedOrg": True}) + "\n", 0),
        ("explicit-null-code", '{"status":"PASS","code":null,"addressMatches":true,"v1Rejected":true,"joinedExpectedOrg":true}\n', 0),
        ("explicit-null-stopReason", '{"status":"FAIL","code":"GUI_ACCEPTANCE_FAILED","stopReason":null,"addressMatches":true,"v1Rejected":true,"joinedExpectedOrg":false}\n', 0),
        ("duplicate-key", '{"status":"FAIL","status":"PASS","addressMatches":true,"v1Rejected":true,"joinedExpectedOrg":true}\n', 0),
        ("pass-with-false-bool", json.dumps({"status": "PASS", "addressMatches": True, "v1Rejected": False, "joinedExpectedOrg": True}) + "\n", 0),
    ):
        v, ev = agent_mod["parse_browser_stdout_report"](
            raw_stdout, segment="S8", mode="build", protected=protected, exit_code=rc,
        )
        assert v.status == "FAIL", label
        assert v.code == "REGISTRY_OUTCOME_UNKNOWN", label
        assert v.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}, label
        assert ev["cleanupIncomplete"] is True, label

    crashing = tmp_path / "crashing-browser.py"
    crashing.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, sys",
                "_ = sys.stdin.read()",
                "sys.stdout.write(json.dumps({'status': 'PASS', 'addressMatches': True, 'v1Rejected': True, 'joinedExpectedOrg': True}) + '\\n')",
                "raise SystemExit(17)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    crashing.chmod(0o700)
    tracker = agent_mod["RunDefaultTracker"]()
    v_crash, ev_crash = agent_mod["invoke_browser_acceptance"](
        crashing,
        segment="S8",
        stdin_payload=payload,
        browser_root=tmp_path / "b-crash",
        protected=protected,
        command_prefix=(sys.executable,),
        default_tracker=tracker,
    )
    assert v_crash.status == "FAIL" and v_crash.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_crash.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
    assert ev_crash["exitCode"] == 17 and tracker.fatal_triggered is True

    ag = agent_mod["run_s8"].__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    fake_mobe = tmp_path / "fake-mobe-crash"
    _write_fake_mobe_gui(fake_mobe, port_base=43100)
    cleaned_orgs: list[str] = []
    default_reads: list[str] = []
    stopped_daemons: list[str] = []

    class _FakeDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            tn = self.root / "home" / "tailnet" / "membership.json"
            tn.parent.mkdir(parents=True, exist_ok=True)
            tn.write_text(json.dumps({"tailnets": {}}), encoding="utf-8")

        def ps(self) -> dict[str, Any]:
            return {"forwarding": {"slots": {"assigned": []}, "peers": []}}

        def stop(self) -> None:
            stopped_daemons.append(self.name)

        def wait_stopped(self) -> None:
            return None

    orig_invoke = ag["invoke_browser_acceptance"]
    monkeypatch.setitem(ag, "IsolatedDaemon", _FakeDaemon)
    monkeypatch.setitem(ag, "staging_login_account", lambda d, _p, _b, acc, **_k: _identity(acc.index, f"owner-{acc.index}", f"ou_{acc.index}", f"d.cr{acc.index:02d}00000000000000000000000001"))
    monkeypatch.setitem(ag, "configure_and_start_daemon", lambda *_a, **_k: None)
    monkeypatch.setitem(ag, "create_accepting_root_org", lambda *_a, **_k: (org_id, _make_v2_address(org_id)))
    monkeypatch.setitem(ag, "daemon_request", lambda *_a, **_k: {"orgs": []})
    monkeypatch.setitem(ag["capture_home_baseline"].__globals__, "daemon_request", lambda *_a, **_k: {"orgs": []})
    monkeypatch.setitem(ag, "cleanup_org_on_authority", lambda _d, name, **_k: cleaned_orgs.append(name))
    monkeypatch.setitem(ag, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-cr-{acc.index}")
    monkeypatch.setitem(ag, "registry_get_default", lambda _i, tok, **_k: (default_reads.append(tok) or 404, None))
    monkeypatch.setitem(ag, "invoke_browser_acceptance", lambda *a, **kw: orig_invoke(*a, **{**kw, "command_prefix": (sys.executable,)}))
    monkeypatch.setitem(ag, "REPO_ROOT", tmp_path)
    monkeypatch.setitem(ag, "BROWSER_ACCEPTANCE_SCRIPT_RELPATH", crashing.name)

    seg_tracker = ag["RunDefaultTracker"]()
    v_seg, ev_seg = agent_mod["run_s8"](
        tmp_path / "run-crash", fake_mobe, config, profile, {"host": "127.0.0.1"}, None, set(), default_tracker=seg_tracker,
    )
    assert v_seg.status == "FAIL" and v_seg.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_seg.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
    assert ev_seg["cleanupIncomplete"] is True
    assert cleaned_orgs == []
    assert len(default_reads) == 2
    assert set(stopped_daemons) == {"s8-auth", "s8-join"}


def test_gui_host_strict_startup_shape_grant_validation_distinct_origins_and_timeout_teardown(
    tmp_path: Path,
) -> None:
    agent_mod = runpy.run_path(str(AGENT_RUN))
    d_root = tmp_path / "strict-gui"
    handoff = d_root / "home" / "state" / "gui" / "launch.url"
    handoff.parent.mkdir(parents=True, exist_ok=True)

    def _run_bad(record: dict[str, Any], launch_text: str, *, mode: str = "build") -> None:
        handoff.write_text(launch_text, encoding="utf-8")
        handoff.chmod(0o600)
        exe = tmp_path / f"bad-gui-{abs(hash((json.dumps(record, sort_keys=True), launch_text, mode)))}.py"
        exe.write_text(
            f"#!{sys.executable}\nimport json, sys\nsys.stdout.write({json.dumps(record)!r} + '\\n')\nsys.stdout.flush()\nsys.stdin.readline()\n",
            encoding="utf-8",
        )
        exe.chmod(0o700)
        with pytest.raises(agent_mod["ScenarioFailure"]) as exc_info:
            agent_mod["start_isolated_gui_host"](exe, SimpleNamespace(root=d_root), mode=mode, protected=set(), timeout=5.0)
        assert exc_info.value.code == "GUI_HOST_INVALID"

    valid_rec = {
        "ok": True,
        "record_version": 1,
        "url": "http://127.0.0.1:41555/",
        "port": 41555,
        "handoff_path": str(handoff),
        "backend_driver": "daemon",
        "live_source": False,
    }
    _run_bad({k: v for k, v in valid_rec.items() if k != "ok"}, "http://127.0.0.1:41555/#grant=validToken123456\n")
    _run_bad({**valid_rec, "ok": False}, "http://127.0.0.1:41555/#grant=validToken123456\n")
    _run_bad({k: v for k, v in valid_rec.items() if k != "live_source"}, "http://127.0.0.1:41555/#grant=validToken123456\n")
    _run_bad({**valid_rec, "url": "http://user:pw@127.0.0.1:41555/"}, "http://127.0.0.1:41555/#grant=validToken123456\n")
    _run_bad(valid_rec, "http://user:pw@127.0.0.1:41555/#grant=validToken123456\n")
    _run_bad(valid_rec, "http://127.0.0.1:41555/#notgrant=abc\n")
    _run_bad(valid_rec, "http://127.0.0.1:41555/#grant=\n")
    _run_bad(valid_rec, "http://127.0.0.1:41555/#grant=tok&extra=1\n")
    _run_bad(valid_rec, "http://localhost:41555/#grant=validToken123456\n")

    org_id = "11111111-1111-4111-8111-111111111111"
    with pytest.raises(agent_mod["ScenarioFailure"]) as same_origin:
        agent_mod["build_browser_stdin_payload"](
            mode="build",
            authority_launch_url="http://127.0.0.1:41555/#grant=tokOne123456",
            joiner_launch_url="http://127.0.0.1:41555/#grant=tokTwo123456",
            org_name="group-same-origin",
            org_id=org_id,
            org_address=_make_v2_address(org_id),
        )
    assert same_origin.value.code == "GUI_HOST_INVALID"

    pid_file = tmp_path / "descendant.pid"
    orphan_leader = tmp_path / "orphan-leader.py"
    orphan_leader.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import pathlib, subprocess, sys",
                f"child = subprocess.Popen([{sys.executable!r}, '-c', 'import time; time.sleep(60)'])",
                f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8')",
                "raise SystemExit(0)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    orphan_leader.chmod(0o700)
    proc = subprocess.Popen(
        [sys.executable, str(orphan_leader)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    group = agent_mod["capture_process_group"](proc)
    proc.wait(timeout=5.0)
    deadline = time.monotonic() + 5.0
    while not pid_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    os.kill(child_pid, 0)
    agent_mod["_terminate_process_group"](proc, group=group, wait_seconds=5.0)
    gone = False
    wait_dead = time.monotonic() + 5.0
    while time.monotonic() < wait_dead:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            gone = True
            break
        time.sleep(0.05)
    assert gone is True, f"surviving descendant pid {child_pid} was not terminated after leader exited"

    sleeper_gui = tmp_path / "sleeper-gui.py"
    sleeper_pid = tmp_path / "sleeper-gui.pid"
    sleeper_gui.write_text(
        f"#!{sys.executable}\nimport os, pathlib, time\npathlib.Path({str(sleeper_pid)!r}).write_text(str(os.getpid()), encoding='utf-8')\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    sleeper_gui.chmod(0o700)

    def _alarm(_sig: int, _frame: object) -> None:
        raise agent_mod["ScenarioTimeout"]("overall deadline during GUI start", step="deadline", item="overall", code="OVERALL_TIMEOUT")

    prev = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, 0.25)
    try:
        with pytest.raises(agent_mod["ScenarioTimeout"]):
            agent_mod["start_isolated_gui_host"](
                sleeper_gui, SimpleNamespace(root=d_root), mode="build", protected=set(), timeout=10.0,
            )
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, prev)
    if sleeper_pid.is_file():
        spid = int(sleeper_pid.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(spid, 0)

    sleeper_browser = tmp_path / "sleeper-browser.py"
    browser_pid_file = tmp_path / "sleeper-browser.pid"
    sleeper_browser.write_text(
        f"#!{sys.executable}\nimport os, pathlib, sys, time\n_ = sys.stdin.read()\npathlib.Path({str(browser_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    sleeper_browser.chmod(0o700)
    browser_stdin = agent_mod["build_browser_stdin_payload"](
        mode="build",
        authority_launch_url="http://127.0.0.1:41555/#grant=tokOne123456",
        joiner_launch_url="http://127.0.0.1:41556/#grant=tokTwo123456",
        org_name="group-browser-timeout",
        org_id=org_id,
        org_address=_make_v2_address(org_id),
    )
    prev2 = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, 0.25)
    try:
        with pytest.raises(agent_mod["ScenarioTimeout"]):
            agent_mod["invoke_browser_acceptance"](
                sleeper_browser,
                segment="S8",
                stdin_payload=browser_stdin,
                browser_root=tmp_path / "b-sigalrm",
                protected=set(),
                timeout=10.0,
                command_prefix=(sys.executable,),
            )
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, prev2)
    if browser_pid_file.is_file():
        bpid = int(browser_pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(bpid, 0)


def test_post_delete_authority_baseline_check_and_s7_three_account_precondition(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    agent_mod = runpy.run_path(str(AGENT_RUN))
    ag = agent_mod["run_s8"].__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    two_acc_config = SimpleNamespace(
        tailcat_binary=config.tailcat_binary,
        labrelay_binary=config.labrelay_binary,
        staging_issuer=config.staging_issuer,
        prod_issuer=config.prod_issuer,
        accounts=config.accounts[:2],
        secret_literals=config.secret_literals,
    )
    v_s7_blk, _ = agent_mod["run_s7"](
        tmp_path / "s7-two-acc", Path(sys.executable), two_acc_config, profile, {"host": "127.0.0.1"}, None, set(),
    )
    assert v_s7_blk.status == "BLOCKED"

    fake_mobe = tmp_path / "fake-mobe-postdel"
    _write_fake_mobe_gui(fake_mobe, port_base=43400)
    org_id = "55555555-5555-4555-8555-555555555555"
    base_auth_id = "66666666-6666-4666-8666-666666666666"
    base_join_id = "77777777-7777-4777-8777-777777777777"
    org_addr = _make_v2_address(org_id)
    state: dict[str, Any] = {
        "auth_orgs": [{"org": "pre-auth", "spaceId": base_auth_id, "state": "active"}],
        "join_orgs": [{"org": "pre-join", "spaceId": base_join_id, "state": "active"}],
        "auth_members": [],
    }
    homes: dict[str, Path] = {}

    class _FakePostDelDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            homes[name] = root
            tn = root / "home" / "tailnet" / "membership.json"
            tn.parent.mkdir(parents=True, exist_ok=True)
            base_tid = base_auth_id if name.endswith("-auth") else base_join_id
            tn.write_text(json.dumps({"tailnets": {base_tid: {"role": "authority", "closed": False, "members": {}}}}), encoding="utf-8")

        def ps(self) -> dict[str, Any]:
            return {"forwarding": {"slots": {"assigned": []}, "peers": []}}

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

    fake_node = tmp_path / "pass-node.py"
    fake_node.write_text(
        f"#!{sys.executable}\nimport json, sys\n_ = sys.stdin.read()\nsys.stdout.write(json.dumps({{'status': 'PASS', 'addressMatches': True, 'v1Rejected': True, 'joinedExpectedOrg': True}}) + '\\n')\n",
        encoding="utf-8",
    )
    fake_node.chmod(0o700)
    orig_invoke = ag["invoke_browser_acceptance"]

    def _create_org(daemon: Any, org_name: str, **_k: Any) -> tuple[str, str]:
        state["auth_orgs"].append({"org": org_name, "spaceId": org_id, "state": "active"})
        tn = daemon.root / "home" / "tailnet" / "membership.json"
        store = json.loads(tn.read_text(encoding="utf-8"))
        store["tailnets"][org_id] = {"role": "authority", "closed": False, "members": {}}
        tn.write_text(json.dumps(store), encoding="utf-8")
        return org_id, org_addr

    def _invoke(*a: Any, **kw: Any) -> tuple[Any, dict[str, Any]]:
        res = orig_invoke(*a, **{**kw, "command_prefix": (sys.executable,)})
        state["join_orgs"].append({"org": "joined", "spaceId": org_id, "state": "active"})
        state["auth_members"].append({"user": "user:owner-1"})
        tn = homes["s8-join"] / "home" / "tailnet" / "membership.json"
        store = json.loads(tn.read_text(encoding="utf-8"))
        store["tailnets"][org_id] = {"role": "member", "closed": False, "members": {}}
        tn.write_text(json.dumps(store), encoding="utf-8")
        return res

    def _rpc(daemon: Any, method: str, params: dict[str, Any], **_k: Any) -> dict[str, Any]:
        if method == "org.list":
            return {"orgs": list(state["auth_orgs"] if daemon.name.endswith("-auth") else state["join_orgs"])}
        if method == "orgfs.members":
            return {"members": list(state["auth_members"])}
        return {"ok": True}

    def _cleanup_left_unclosed(_daemon: Any, _org_name: str, **_k: Any) -> None:
        state["auth_orgs"] = [r for r in state["auth_orgs"] if r["spaceId"] != org_id]

    monkeypatch.setitem(ag, "IsolatedDaemon", _FakePostDelDaemon)
    monkeypatch.setitem(ag, "staging_login_account", lambda d, _p, _b, acc, **_k: _identity(acc.index, f"owner-{acc.index}", f"ou_{acc.index}", f"d.pd{acc.index:02d}00000000000000000000000001"))
    monkeypatch.setitem(ag, "configure_and_start_daemon", lambda *_a, **_k: None)
    monkeypatch.setitem(ag, "create_accepting_root_org", _create_org)
    monkeypatch.setitem(ag, "daemon_request", _rpc)
    monkeypatch.setitem(ag["capture_home_baseline"].__globals__, "daemon_request", _rpc)
    monkeypatch.setitem(ag, "cleanup_org_on_authority", _cleanup_left_unclosed)
    monkeypatch.setitem(ag, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-pd-{acc.index}")
    monkeypatch.setitem(ag, "registry_get_default", lambda *_a, **_k: (404, None))
    monkeypatch.setitem(ag, "invoke_browser_acceptance", _invoke)
    monkeypatch.setitem(ag, "REPO_ROOT", tmp_path)
    monkeypatch.setitem(ag, "BROWSER_ACCEPTANCE_SCRIPT_RELPATH", fake_node.name)

    v_leftover, _ = agent_mod["run_s8"](
        tmp_path / "run-postdel-fail", fake_mobe, config, profile, {"host": "127.0.0.1"}, None, set(), default_tracker=ag["RunDefaultTracker"](),
    )
    assert v_leftover.status == "FAIL" and v_leftover.code == "POST_DELETE_STATE_MISMATCH"


def test_detached_chromium_pid_handoff_crashing_node_birthless_refusal_and_unverifiable_teardown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    agent_mod = runpy.run_path(str(AGENT_RUN))
    bridge_mod = runpy.run_path(str(ROOT / "contract/e2e/_org_network_membership_gui_bridge.py"))
    org_id = "88888888-8888-4888-8888-888888888888"
    stdin_payload = agent_mod["build_browser_stdin_payload"](
        mode="build",
        authority_launch_url="http://127.0.0.1:43501/#grant=authGrantCustody01",
        joiner_launch_url="http://127.0.0.1:43502/#grant=joinGrantCustody02",
        org_name="group-s8-custody",
        org_id=org_id,
        org_address=_make_v2_address(org_id),
    )

    killed_pgids: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed_pgids.append(pgid) if sig != 0 else 0)
    birthless = bridge_mod["TrackedProcessGroup"](pgid=999991, leader_pid=999991, birth=None)
    assert bridge_mod["_group_safe_to_signal"](birthless) is False
    bridge_mod["_kill_tracked_group"](birthless, wait_seconds=0.5)
    assert killed_pgids == []
    monkeypatch.undo()

    detached_pid_echo = tmp_path / "detached-chromium.pid.observed"
    crashing_node = tmp_path / "crashing-node-detached-chromium.py"
    crashing_node.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import os, pathlib, subprocess, sys, time",
                "_ = sys.stdin.read()",
                f"child = subprocess.Popen([{sys.executable!r}, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)",
                "tmp = pathlib.Path(os.environ['TMPDIR'])",
                "staging = tmp / 'chromium.pid.tmp'",
                "staging.write_text(f'{child.pid}\\n', encoding='utf-8')",
                "os.chmod(staging, 0o600)",
                "os.replace(staging, tmp / 'chromium.pid')",
                f"pathlib.Path({str(detached_pid_echo)!r}).write_text(str(child.pid), encoding='utf-8')",
                "time.sleep(0.2)",
                "os._exit(19)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    crashing_node.chmod(0o700)
    tracker = agent_mod["RunDefaultTracker"]()
    crash_started = time.monotonic()
    v_crash, ev_crash = agent_mod["invoke_browser_acceptance"](
        crashing_node,
        segment="S8",
        stdin_payload=stdin_payload,
        browser_root=tmp_path / "b-detached-crash",
        protected=set(),
        command_prefix=(sys.executable,),
        default_tracker=tracker,
    )
    assert time.monotonic() - crash_started < 10.0
    detached_pid = int(detached_pid_echo.read_text(encoding="utf-8").strip())
    dead = False
    wait_until = time.monotonic() + 5.0
    while time.monotonic() < wait_until:
        try:
            os.kill(detached_pid, 0)
        except ProcessLookupError:
            dead = True
            break
        time.sleep(0.05)
    assert dead is True, f"detached Chromium stand-in pid {detached_pid} survived crashing Node"
    assert v_crash.status == "FAIL" and v_crash.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_crash.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
    assert tracker.fatal_triggered is True and ev_crash["cleanupIncomplete"] is True
    assert str(detached_pid) not in json.dumps(ev_crash)

    timeout_pid_echo = tmp_path / "timeout-detached-chromium.pid"
    timeout_node = tmp_path / "timeout-node-detached-chromium.py"
    timeout_node.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import os, pathlib, subprocess, sys, time",
                "_ = sys.stdin.read()",
                f"child = subprocess.Popen([{sys.executable!r}, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)",
                "tmp = pathlib.Path(os.environ['TMPDIR'])",
                "staging = tmp / 'chromium.pid.tmp'",
                "staging.write_text(f'{child.pid}\\n', encoding='utf-8')",
                "os.chmod(staging, 0o600)",
                "os.replace(staging, tmp / 'chromium.pid')",
                f"pathlib.Path({str(timeout_pid_echo)!r}).write_text(str(child.pid), encoding='utf-8')",
                "time.sleep(60)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    timeout_node.chmod(0o700)
    to_tracker = agent_mod["RunDefaultTracker"]()
    v_to, ev_to = agent_mod["invoke_browser_acceptance"](
        timeout_node,
        segment="S8",
        stdin_payload=stdin_payload,
        browser_root=tmp_path / "b-detached-timeout",
        protected=set(),
        timeout=0.35,
        command_prefix=(sys.executable,),
        default_tracker=to_tracker,
    )
    to_pid = int(timeout_pid_echo.read_text(encoding="utf-8").strip())
    to_dead = False
    to_wait = time.monotonic() + 5.0
    while time.monotonic() < to_wait:
        try:
            os.kill(to_pid, 0)
        except ProcessLookupError:
            to_dead = True
            break
        time.sleep(0.05)
    assert to_dead is True, f"detached Chromium stand-in pid {to_pid} survived browser timeout"
    assert v_to.status == "FAIL" and v_to.code == "REGISTRY_OUTCOME_UNKNOWN" and ev_to["browserTimeout"] is True
    assert to_tracker.fatal_triggered is True

    clean_browser_root = tmp_path / "b-detached-clean"
    birth_observed = clean_browser_root / "birth-observed"
    bridge_module = sys.modules[agent_mod["invoke_browser_acceptance"].__module__]
    original_birth_identity = bridge_module.process_birth_identity

    def _mark_observed_birth(pid: int) -> Any:
        """Tell the clean stand-in when the checker has read its child's birth.

        #1975: the stand-in used to exit 0.1s after writing chromium.pid while
        the checker polls every 10ms, so a slow machine could read the birth
        identity only after the child was gone and be failed for an
        unverifiable teardown.  The stand-in now waits for this marker instead
        of for a duration.  Only the pid recorded in chromium.pid arms the
        marker, so every other scene and every other process is untouched, and
        the product rule that an unreadable birth fails the run stays as it is.
        """

        birth = original_birth_identity(pid)
        if birth is not None:
            try:
                recorded = int(
                    (clean_browser_root / "tmp" / "chromium.pid")
                    .read_text(encoding="utf-8")
                    .strip()
                )
            except (OSError, ValueError):
                recorded = None
            if recorded == pid:
                birth_observed.write_text(str(pid), encoding="utf-8")
        return birth

    monkeypatch.setattr(bridge_module, "process_birth_identity", _mark_observed_birth)

    clean_node = tmp_path / "clean-node-detached-chromium.py"
    clean_node.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, os, pathlib, subprocess, sys, time",
                "_ = sys.stdin.read()",
                f"child = subprocess.Popen([{sys.executable!r}, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)",
                "tmp = pathlib.Path(os.environ['TMPDIR'])",
                "staging = tmp / 'chromium.pid.tmp'",
                "staging.write_text(f'{child.pid}\\n', encoding='utf-8')",
                "os.chmod(staging, 0o600)",
                "os.replace(staging, tmp / 'chromium.pid')",
                f"marker = pathlib.Path({str(birth_observed)!r})",
                "deadline = time.monotonic() + 30",
                "while not marker.exists() and time.monotonic() < deadline:",
                "    time.sleep(0.005)",
                "child.terminate()",
                "child.wait(timeout=5)",
                "sys.stdout.write(json.dumps({'status': 'PASS', 'addressMatches': True, 'v1Rejected': True, 'joinedExpectedOrg': True}) + '\\n')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    clean_node.chmod(0o700)
    clean_tracker = agent_mod["RunDefaultTracker"]()
    v_clean, _ = agent_mod["invoke_browser_acceptance"](
        clean_node,
        segment="S8",
        stdin_payload=stdin_payload,
        browser_root=clean_browser_root,
        protected=set(),
        command_prefix=(sys.executable,),
        default_tracker=clean_tracker,
    )
    assert v_clean.status == "PASS" and clean_tracker.fatal_triggered is False

    blocked_node = tmp_path / "blocked-no-chromium.py"
    blocked_node.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, sys",
                "_ = sys.stdin.read()",
                "sys.stdout.write(json.dumps({'status': 'BLOCKED', 'code': 'BROWSER_UNAVAILABLE', 'addressMatches': False, 'v1Rejected': False, 'joinedExpectedOrg': False}) + '\\n')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    blocked_node.chmod(0o700)
    blk_tracker = agent_mod["RunDefaultTracker"]()
    v_blk, _ = agent_mod["invoke_browser_acceptance"](
        blocked_node,
        segment="S8",
        stdin_payload=stdin_payload,
        browser_root=tmp_path / "b-blocked-nospawn",
        protected=set(),
        command_prefix=(sys.executable,),
        default_tracker=blk_tracker,
    )
    assert v_blk.status == "BLOCKED" and v_blk.code == "BROWSER_UNAVAILABLE" and blk_tracker.fatal_triggered is False

    unverified_node = tmp_path / "unverified-pid-node.py"
    unverified_node.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "import json, os, pathlib, sys",
                "_ = sys.stdin.read()",
                "tmp = pathlib.Path(os.environ['TMPDIR'])",
                "p = tmp / 'chromium.pid'",
                "p.write_text('not-a-valid-pid\\n', encoding='utf-8')",
                "os.chmod(p, 0o600)",
                "sys.stdout.write(json.dumps({'status': 'PASS', 'addressMatches': True, 'v1Rejected': True, 'joinedExpectedOrg': True}) + '\\n')",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    unverified_node.chmod(0o700)

    ag = agent_mod["run_s8"].__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    fake_mobe = tmp_path / "fake-mobe-unverif"
    _write_fake_mobe_gui(fake_mobe, port_base=43600)
    cleaned_orgs: list[str] = []
    default_reads: list[str] = []

    class _FakeUnverifDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            tn = root / "home" / "tailnet" / "membership.json"
            tn.parent.mkdir(parents=True, exist_ok=True)
            tn.write_text(json.dumps({"tailnets": {}}), encoding="utf-8")

        def ps(self) -> dict[str, Any]:
            return {"forwarding": {"slots": {"assigned": []}, "peers": []}}

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

    orig_invoke = ag["invoke_browser_acceptance"]
    monkeypatch.setitem(ag, "IsolatedDaemon", _FakeUnverifDaemon)
    monkeypatch.setitem(ag, "staging_login_account", lambda d, _p, _b, acc, **_k: _identity(acc.index, f"owner-{acc.index}", f"ou_{acc.index}", f"d.uv{acc.index:02d}00000000000000000000000001"))
    monkeypatch.setitem(ag, "configure_and_start_daemon", lambda *_a, **_k: None)
    monkeypatch.setitem(ag, "create_accepting_root_org", lambda *_a, **_k: (org_id, _make_v2_address(org_id)))
    monkeypatch.setitem(ag, "daemon_request", lambda *_a, **_k: {"orgs": []})
    monkeypatch.setitem(ag["capture_home_baseline"].__globals__, "daemon_request", lambda *_a, **_k: {"orgs": []})
    monkeypatch.setitem(ag, "cleanup_org_on_authority", lambda _d, name, **_k: cleaned_orgs.append(name))
    monkeypatch.setitem(ag, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-uv-{acc.index}")
    monkeypatch.setitem(ag, "registry_get_default", lambda _i, tok, **_k: (default_reads.append(tok) or 404, None))
    monkeypatch.setitem(ag, "invoke_browser_acceptance", lambda *a, **kw: orig_invoke(*a, **{**kw, "command_prefix": (sys.executable,)}))
    monkeypatch.setitem(ag, "REPO_ROOT", tmp_path)
    monkeypatch.setitem(ag, "BROWSER_ACCEPTANCE_SCRIPT_RELPATH", unverified_node.name)

    uv_tracker = ag["RunDefaultTracker"]()
    v_uv, ev_uv = agent_mod["run_s8"](
        tmp_path / "run-unverif", fake_mobe, config, profile, {"host": "127.0.0.1"}, None, set(), default_tracker=uv_tracker,
    )
    assert v_uv.status == "FAIL" and v_uv.code == "REGISTRY_OUTCOME_UNKNOWN"
    assert v_uv.extra == {"stopRun": True, "stopReason": "registry_outcome_unknown"}
    assert ev_uv["cleanupIncomplete"] is True and ev_uv["browserTeardownIncomplete"] is True
    assert cleaned_orgs == [] and len(default_reads) == 2 and uv_tracker.fatal_triggered is True
