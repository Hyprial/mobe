# Unit and policy tests for scripts/verify/org_data_trial.py and
# .github/workflows/org-data-trial.yml. Never invokes mobe; verifies
# workflow public-repo safety, isolation guardrails, sitecustomize fencing,
# SQLite table inventory hashing, and strict redaction of public logs.
"""Tests for the isolated 0.5.6.2 organization-data trial."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = ROOT / "scripts" / "verify" / "org_data_trial.py"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "org-data-trial.yml"
PINNED_USES_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def _load_trial_module():
    spec = importlib.util.spec_from_file_location("org_data_trial", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_workflow_public_safety_and_triggers() -> None:
    assert WORKFLOW_PATH.is_file(), f"missing workflow: {WORKFLOW_PATH}"
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "secrets." not in raw
    assert "upload-artifact" not in raw
    assert "download-artifact" not in raw

    doc = yaml.safe_load(raw)
    assert isinstance(doc, dict)
    on_block = doc.get("on", doc.get(True))
    assert on_block == {"push": {"branches": ["test/org-data-trial"]}}
    assert doc.get("permissions") == {"contents": "read"}

    jobs = doc.get("jobs")
    assert isinstance(jobs, dict) and jobs
    runners: set[str] = set()
    for job_name, job in jobs.items():
        assert isinstance(job, dict), job_name
        assert "environment" not in job
        assert "permissions" not in job or job["permissions"] == {"contents": "read"}
        runs_on = job.get("runs-on")
        if isinstance(runs_on, str):
            runners.add(runs_on)
        steps = job.get("steps", [])
        assert isinstance(steps, list) and steps
        for step in steps:
            uses = step.get("uses")
            if uses is not None:
                assert PINNED_USES_RE.match(uses), f"unpinned action in {job_name}: {uses}"
                if uses.startswith("actions/checkout@"):
                    with_cfg = step.get("with", {})
                    assert with_cfg.get("persist-credentials") is False
                    assert with_cfg.get("fetch-depth") == 0
    assert {"ubuntu-latest", "windows-2025"} <= runners


def test_validate_isolated_root_rejects_home_subpaths(tmp_path: Path) -> None:
    mod = _load_trial_module()
    fake_home = (tmp_path / "real-home").resolve()
    fake_home.mkdir()
    outside = (tmp_path / "outside-root").resolve()
    outside.mkdir()

    with pytest.raises(ValueError):
        mod.validate_isolated_root(fake_home, forbidden_homes=(fake_home,))
    with pytest.raises(ValueError):
        mod.validate_isolated_root(fake_home / "nested", forbidden_homes=(fake_home,))
    assert mod.validate_isolated_root(outside, forbidden_homes=(fake_home,)) == outside


def test_build_isolated_env_strips_proxies_and_sets_isolation(tmp_path: Path) -> None:
    mod = _load_trial_module()
    root = (tmp_path / "trial-root").resolve()
    root.mkdir()
    base = {
        "PATH": "/usr/bin:/bin",
        "HTTP_PROXY": "http://proxy.invalid:8080",
        "https_proxy": "http://proxy.invalid:8080",
        "ALL_PROXY": "socks5://proxy.invalid:1080",
        "NO_PROXY": "*",
        "PYTHONPATH": "/some/existing/path",
    }
    env = mod.build_isolated_env(base, root)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy", "PYTHONPATH"):
        assert key not in env
    assert env["MOBE_HOME"] == str(root / "home")
    assert env["HARNESS_STATE_DIR"] == str(root / "state")
    assert env["MOBE_NETWORK_ISOLATED"] == "1"
    assert env["MOBE_SERVICE_AUTOINSTALL"] == "0"
    assert env["MOBE_DAEMON_AUTOSTART"] == "0"
    assert env["HOME"] == str(root / "user-home")
    assert env["XDG_CONFIG_HOME"] == str(root / "xdg-config")
    assert env["UV_TOOL_DIR"] == str(root / "uv-tools")
    assert env["UV_TOOL_BIN_DIR"] == str(root / "uv-bin")


def test_scoped_registry_fixture_install_fence_and_removal(tmp_path: Path) -> None:
    mod = _load_trial_module()
    root = (tmp_path / "trial-root").resolve()
    root.mkdir()
    (root / "home").mkdir()
    (root / "state").mkdir()
    tool_dir = (root / "uv-tools").resolve()
    tool_dir.mkdir()
    env = mod.build_isolated_env({"PATH": "/usr/bin:/bin"}, root)

    startup = mod.install_scoped_registry_fixture(env, root, ROOT, tool_dir)
    assert startup.is_file()
    assert "PYTHONPATH" in env

    non_daemon = subprocess.run(
        [sys.executable, "-c", "print('ok')"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert non_daemon.returncode == 0
    assert non_daemon.stdout.strip() == "ok"

    mod.remove_scoped_registry_fixture(env, root)
    assert not startup.exists()
    assert "PYTHONPATH" not in env


def test_sqlite_snapshot_redacts_secrets_and_paths(tmp_path: Path) -> None:
    mod = _load_trial_module()
    root = (tmp_path / "secret-user-path").resolve()
    db_path = root / "home" / "state" / "orgfs.sqlite3"
    db_path.parent.mkdir(parents=True)
    secret_token = "tok-super-secret-value-99999"
    secret_invite = "mobe-invite://secret-link-payload"
    secret_email = "alice.private@example.com"

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE org_rows (id INTEGER PRIMARY KEY, body TEXT, raw BLOB)")
        conn.execute(
            "INSERT INTO org_rows (id, body, raw) VALUES (?, ?, ?)",
            (1, f"{secret_token} {secret_invite} {secret_email}", b"\x00\x01secret-key-bytes"),
        )
        conn.commit()
    finally:
        conn.close()

    snap1 = mod.snapshot_sqlite_tables(root)
    serialized = json.dumps(snap1, sort_keys=True)
    assert secret_token not in serialized
    assert secret_invite not in serialized
    assert secret_email not in serialized
    assert "secret-key-bytes" not in serialized
    assert "secret-user-path" not in serialized
    assert "/" not in serialized
    assert "\\" not in serialized
    assert len(snap1) == 1
    assert snap1[0]["db"] == "orgfs.sqlite3"
    assert snap1[0]["scope"] == "home"
    assert snap1[0]["tables"][0]["table"] == "org_rows"
    assert snap1[0]["tables"][0]["rows"] == 1
    assert len(snap1[0]["tables"][0]["sha256"]) == 64

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO org_rows (id, body, raw) VALUES (?, ?, ?)", (2, "second", b"\x02"))
        conn.commit()
    finally:
        conn.close()

    snap2 = mod.snapshot_sqlite_tables(root)
    diff = mod.compare_sqlite_snapshots(snap1, snap2)
    assert diff["dbCountBefore"] == 1
    assert diff["dbCountAfter"] == 1
    assert diff["changedTables"] == ["home:orgfs.sqlite3:org_rows"]


def test_org_create_and_list_summaries_never_leak_raw_fields() -> None:
    mod = _load_trial_module()
    raw_org = "group-11111111-2222-4333-8444-555555555555"
    raw_space = "11111111-2222-4333-8444-555555555555"
    raw_acl = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    cmd_ok = mod.CmdResult(returncode=0, stdout="{}", stderr="/Users/alice/secret", timed_out=False)

    create_summary, created_ref = mod.summarize_org_create(
        {
            "ok": True,
            "org": raw_org,
            "spaceId": raw_space,
            "aclSpaceId": raw_acl,
            "name": "trial-org",
            "tailnetInitialized": False,
            "published": None,
            "invite": "mobe-invite://must-not-appear",
            "token": "secret-token-xyz",
        },
        cmd_ok,
        expected_name="trial-org",
    )
    assert created_ref == (raw_org, raw_space)
    create_blob = json.dumps(create_summary, sort_keys=True)
    for forbidden in (raw_org, raw_space, raw_acl, "mobe-invite", "secret-token-xyz", "/Users/alice"):
        assert forbidden not in create_blob
    assert create_summary["ok"] is True
    assert create_summary["nameMatches"] is True
    assert create_summary["tailnetInitialized"] is False
    assert create_summary["publishedIsNone"] is True

    list_summary = mod.summarize_org_list(
        {
            "ok": True,
            "orgs": [
                {
                    "org": raw_org,
                    "spaceId": raw_space,
                    "role": "owner",
                    "devices": 1,
                    "state": "active",
                    "name": "trial-org",
                    "authorityDevice": "node-secret-id",
                }
            ],
            "leftOrgs": [],
        },
        cmd_ok,
        expected_org=raw_org,
        expected_space_id=raw_space,
        expected_name="trial-org",
    )
    list_blob = json.dumps(list_summary, sort_keys=True)
    for forbidden in (raw_org, raw_space, "node-secret-id", "/Users/alice"):
        assert forbidden not in list_blob
    assert list_summary["ok"] is True
    assert list_summary["orgCount"] == 1
    assert list_summary["leftOrgCount"] == 0
    assert list_summary["createdOrgPresent"] is True
    assert list_summary["spaceIdMatched"] is True
    assert list_summary["nameMatches"] is True
    assert list_summary["role"] == "owner"
    assert list_summary["state"] == "active"


def test_classify_installer_failure_returns_closed_codes() -> None:
    mod = _load_trial_module()
    assert mod.classify_installer_failure("mobe install: SHA256SUMS missing (HTTP 404) at /Users/a") == "sha256sums_404"
    assert mod.classify_installer_failure("mobe install: SHA-256 mismatch: C:\\Users\\a\\x.whl") == "sha256_mismatch"
    assert mod.classify_installer_failure("mobe install: uv tool install failed") == "uv_install_failed"
    assert mod.classify_installer_failure("mobe install: Installed version mismatch") == "version_mismatch"
    assert mod.classify_installer_failure("mobe install: uv tool dir must return one path") == "tool_dir_error"
    assert mod.classify_installer_failure("arbitrary stderr with /secret/path and token=abc") == "installer_failed"


def test_extract_safe_daemon_diagnostics_keeps_only_codes_types_and_mobe_frames(tmp_path: Path) -> None:
    mod = _load_trial_module()
    state = tmp_path / "state"
    (state / "logs").mkdir(parents=True)
    (state / "daemon-launch.log").write_text(
        'Traceback (most recent call last):\n'
        '  File "D:\\a\\_temp\\mobe-org-trial\\uv-tools\\mobe\\Lib\\site-packages\\mobe\\kernel\\impl\\manysys\\fs\\private_access.py", line 214, in verify_private_directory\n'
        '    raise PermissionError("secret path D:\\\\Users\\\\alice\\\\home is unsafe-acl")\n'
        '  File "D:\\a\\_temp\\mobe-org-trial\\org-registry-fixture\\sitecustomize.py", line 18, in _activate\n'
        'PermissionError: D:\\Users\\alice\\token=xyz123\n',
        encoding="utf-8",
    )
    (state / "logs" / "daemon.jsonl").write_text(
        json.dumps({"event": "daemon.start.failed", "reason": "unsafe-acl", "path": "C:\\Users\\alice\\secret"}) + "\n",
        encoding="utf-8",
    )
    payload = {
        "ok": False,
        "code": "DAEMON_START_FAILED",
        "error": "sensitive C:\\Users\\alice\\home mobe-invite://abc",
        "data": {"exitCode": 1, "errorType": "PermissionError", "daemonEvents": ["daemon.start.begin"]},
    }
    diag = mod.extract_safe_daemon_diagnostics(state, payload, stderr_text="RuntimeError: /Users/bob/secret")
    blob = json.dumps(diag, sort_keys=True)
    for forbidden in ("alice", "bob", "D:", "C:", "xyz123", "mobe-invite", "uv-tools", "site-packages"):
        assert forbidden not in blob
    assert diag["daemonExitCode"] == 1
    assert "PermissionError" in diag["exceptionTypes"]
    assert "RuntimeError" in diag["exceptionTypes"]
    assert "mobe/kernel/impl/manysys/fs/private_access.py:214" in diag["mobeFrames"]
    assert "sitecustomize.py:18" in diag["mobeFrames"]
    assert "daemon.start.failed" in diag["events"]
    assert "unsafe-acl" in diag["reasonCodes"]


