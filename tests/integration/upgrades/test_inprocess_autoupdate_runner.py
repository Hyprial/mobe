"""Focused tests for the in-process autoupdate acceptance runner."""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.configuration.daemon_proxy.policy import resolve as resolve_proxy
from mobe.core.runtime.agent.desired_state.documents import DesiredState

ROOT = Path(__file__).resolve().parents[3]
RUNNER_PATH = ROOT / "contract" / "e2e" / "run-inprocess-autoupdate.py"


def _load_runner(name: str = "inprocess_autoupdate_runner") -> Any:
    spec = importlib.util.spec_from_file_location(name, RUNNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    before = sys.path[:]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = before
    return module


def test_build_isolated_environment_and_restricted_path_isolate_tool_home_and_worker(
    tmp_path: Path,
) -> None:
    runner = _load_runner()
    uv_path = tmp_path / "host-bin" / "uv"
    uv_path.parent.mkdir(parents=True)
    uv_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uv_path.chmod(0o755)
    base_env = {
        "PATH": "/usr/bin:/bin",
        "MOBE_HOME": "/tmp/leaked-home",
        "HARNESS_STATE_DIR": "/tmp/leaked-state",
        "HARNESS_E2E_HOME": "/tmp/leaked-e2e",
        "HARNESS_SOCKET_PATH": "/tmp/leaked.sock",
        "HARNESS_CONFIG": "/tmp/leaked.conf",
        "PYTHONPATH": "/tmp/leaked-pythonpath",
        "MOBE_TAILCAT_BINARY": "/tmp/leaked-tailcat",
        "MOBE_BUILD_SKIP_NATIVE": "1",
        "MOBE_BUILD_ALLOW_GLIBC_RAISE": "1",
        "MOBE_TAILCAT_ALLOW_MISSING": "1",
        "MOBE_TRACK": "internal",
        "MOBE_DL_BASE": "/tmp/leaked-base",
        "MOBE_PROXY": "direct",
        "MOBE_AUTOUPDATE_IN_PROCESS_CHILD": "1",
        "MOBE_AUTOUPDATE_TRIGGER": "manual",
        "MOBE_WORKER_ACTOR": "agent:leak:node:x",
        "MOBE_ZENOH_CONNECT": "should-not-be-inherited",
        "XDG_CONFIG_HOME": "/tmp/leaked-xdg-config",
        "XDG_DATA_HOME": "/tmp/leaked-xdg-data",
        "XDG_BIN_HOME": "/tmp/leaked-xdg-bin",
        "UV_INSTALL_DIR": "/tmp/leaked-uv-install",
    }

    run_root = tmp_path / "run"
    env = runner.build_isolated_environment(run_root, uv=str(uv_path), base_env=base_env)

    assert env["HOME"] == str(run_root / "home")
    assert env["XDG_CONFIG_HOME"] == str(run_root / "home" / ".config")
    assert env["MOBE_HOME"] == str(run_root / "home" / ".mobe")
    assert env["HARNESS_STATE_DIR"] == str(run_root / "home" / ".mobe" / "state")
    assert env["UV_NO_CONFIG"] == "1"
    assert env["UV_TOOL_DIR"] == str(run_root / "tools")
    assert env["UV_TOOL_BIN_DIR"] == str(run_root / "bin")
    assert env["UV_CACHE_DIR"] == str(run_root / "cache")
    assert env["UV_PYTHON_DOWNLOADS"] == "never"
    assert env["MOBE_NETWORK_ISOLATED"] == "1"
    assert env["MOBE_PEER_DISCOVERY"] == "0"
    assert env["MOBE_OWNER"] == "e2e"
    assert env["MOBE_USER_ID"].startswith("ou_")
    assert env["MOBE_NODE_ID"].startswith("e2e-")
    assert ipaddress.ip_address(runner.loopback_host()).is_loopback
    mandatory = resolve_proxy("off", None, (), environ={}, system=lambda: {}).no_proxy
    for entry in mandatory:
        assert entry in env["NO_PROXY"].split(",")
        assert entry in env["no_proxy"].split(",")
    assert str(Path(sys.executable).resolve().parent) in env["PATH"].split(os.pathsep)
    for stripped in (
        "HARNESS_SOCKET_PATH",
        "HARNESS_CONFIG",
        "PYTHONPATH",
        "MOBE_TAILCAT_BINARY",
        "MOBE_BUILD_SKIP_NATIVE",
        "MOBE_BUILD_ALLOW_GLIBC_RAISE",
        "MOBE_TAILCAT_ALLOW_MISSING",
        "MOBE_TRACK",
        "MOBE_DL_BASE",
        "MOBE_PROXY",
        "MOBE_AUTOUPDATE_IN_PROCESS_CHILD",
        "MOBE_AUTOUPDATE_TRIGGER",
        "MOBE_WORKER_ACTOR",
        "MOBE_ZENOH_CONNECT",
        "XDG_DATA_HOME",
        "XDG_BIN_HOME",
        "UV_INSTALL_DIR",
    ):
        assert stripped not in env

    restricted = runner.build_restricted_path(
        bin_dir=run_root / "bin",
        py_bin=run_root / "py-bin",
        uv=str(uv_path),
    ).split(os.pathsep)
    assert str(run_root / "bin") in restricted
    assert str(run_root / "py-bin") in restricted
    assert str(uv_path.parent.resolve()) in restricted
    assert str(runner.FAKE_CODEX.parent) not in restricted

    tool_python = run_root / "tools" / "mobe" / "bin" / "python"
    desired_path = runner.write_path_probe_desired_state(
        run_root / "home" / ".mobe" / "state", tool_python
    )
    parsed = DesiredState.from_json(json.loads(desired_path.read_text(encoding="utf-8")))
    assert len(parsed.harnesses) == 1
    assert parsed.harnesses[0].harness == "codex"
    assert parsed.harnesses[0].name == "path-probe"
    assert parsed.harnesses[0].headless is True
    assert parsed.harnesses[0].command == (str(tool_python), str(runner.FAKE_CODEX))


def test_check_install_prerequisites_and_main_gate_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _load_runner()
    monkeypatch.setattr(runner.shutil, "which", lambda name: f"/bin/{name}")
    present = runner.check_install_prerequisites()
    assert set(present) == {"uv", "git", "curl", "sh"}

    monkeypatch.delenv("MOBE_TAILCAT_BINARY", raising=False)
    assert runner.main() == 2
    assert "RESULT BLOCKED inprocess-autoupdate needs MOBE_TAILCAT_BINARY" in capsys.readouterr().out

    monkeypatch.setattr(runner, "refuse_unisolatable_daemon", lambda *_args, **_kwargs: 3)
    assert runner.main() == 3

    monkeypatch.setattr(
        runner.shutil,
        "which",
        lambda name: None if name == "curl" else f"/usr/bin/{name}",
    )
    with pytest.raises(AssertionError, match="missing: curl"):
        runner.check_install_prerequisites()


def test_last_run_and_apply_log_isolation_block_verdicts(tmp_path: Path) -> None:
    runner = _load_runner()
    apply_log = tmp_path / "autoupdate-apply.log"
    before = {"pid": 1001, "epoch": "epoch-old", "version": runner.INITIAL_VERSION}

    assert (
        runner.apply_log_isolation_block(
            apply_log,
            old_pid=1001,
            old_epoch="epoch-old",
            old_version=runner.INITIAL_VERSION,
        )
        is None
    )

    isolated_refusal = {
        "ok": False,
        "code": "UPGRADE_RESTART_FAILED",
        "data": {
            "upgradeCompleted": True,
            "upgraded": True,
            "restart": {
                "attempted": True,
                "restarted": False,
                "supervision": "lost",
                "supervisionReason": "service-account-home-mismatch",
                "before": before,
            },
        },
    }
    apply_log.write_text(json.dumps(isolated_refusal) + "\n", encoding="utf-8")
    blocked = runner.apply_log_isolation_block(
        apply_log,
        old_pid=1001,
        old_epoch="epoch-old",
        old_version=runner.INITIAL_VERSION,
    )
    assert blocked == isolated_refusal["data"]

    unexpected_failure = {
        "ok": False,
        "code": "UPGRADE_RESTART_FAILED",
        "data": {
            "upgradeCompleted": True,
            "upgraded": True,
            "restart": {
                "attempted": True,
                "restarted": False,
                "supervision": "lost",
                "supervisionReason": "manager-command-failed",
                "before": before,
            },
        },
    }
    apply_log.write_text(json.dumps(unexpected_failure) + "\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="apply failed"):
        runner.apply_log_isolation_block(
            apply_log,
            old_pid=1001,
            old_epoch="epoch-old",
            old_version=runner.INITIAL_VERSION,
        )

    sha = "a" * 64
    settled = {
        "ok": True,
        "track": "stable",
        "resolvedVersion": runner.UPGRADED_VERSION,
        "resolvedSha256": sha,
        "wheelInstalled": True,
        "upgraded": True,
        "restartRequired": False,
        "restart": {
            "restarted": True,
            "awaitingConfirmation": False,
            "after": {
                "pid": 2002,
                "epoch": "epoch-new",
                "version": runner.UPGRADED_VERSION,
            },
        },
        "restartConfirmation": {
            "via": "daemon startup",
            "newPid": 2002,
            "newEpoch": "epoch-new",
        },
        "autoRestart": {
            "scheduled": True,
            "pid": 1500,
            "via": "mobe daemon upgrade apply",
        },
    }
    runner.assert_last_run_settled(
        settled,
        track="stable",
        version=runner.UPGRADED_VERSION,
        sha256=sha,
        new_pid=2002,
        new_epoch="epoch-new",
    )

    for bad_patch in (
        {"notification": {"sent": True}},
        {"resolvedSha256": "b" * 64},
        {"restartRequired": True},
        {"upgraded": False},
        {"autoRestart": {"scheduled": False, "reason": "busy"}},
    ):
        broken = {**settled, **bad_patch}
        with pytest.raises(AssertionError):
            runner.assert_last_run_settled(
                broken,
                track="stable",
                version=runner.UPGRADED_VERSION,
                sha256=sha,
                new_pid=2002,
                new_epoch="epoch-new",
            )


def test_worker_and_scheduler_recovery_checks() -> None:
    runner = _load_runner()
    status = {
        "connectors": [
            {"id": "codex:path-probe", "running": True, "pid": 4202, "lastError": None}
        ]
    }
    row = runner.connector(status)
    runner.assert_worker_recovered(row, old_connector_pid=4101)

    for bad in (
        {"id": "codex:path-probe", "running": False, "pid": 4202, "lastError": None},
        {"id": "codex:path-probe", "running": True, "pid": 4101, "lastError": None},
        {"id": "codex:path-probe", "running": True, "pid": 4202, "lastError": "ENOENT"},
    ):
        with pytest.raises(AssertionError):
            runner.assert_worker_recovered(bad, old_connector_pid=4101)

    digest = "c" * 64
    upgrade_status = {
        "installKind": "script",
        "track": "stable",
        "currentVersion": runner.UPGRADED_VERSION,
        "restartRequired": False,
        "scheduler": {
            "running": True,
            "environmentPathDigest": digest,
        },
    }
    runner.assert_scheduler_inherited_path(
        upgrade_status,
        track="stable",
        expected_version=runner.UPGRADED_VERSION,
        expected_path_digest=digest,
    )
    with pytest.raises(AssertionError):
        runner.assert_scheduler_inherited_path(
            {
                **upgrade_status,
                "scheduler": {"running": True, "environmentPathDigest": "d" * 64},
            },
            track="stable",
            expected_version=runner.UPGRADED_VERSION,
            expected_path_digest=digest,
        )
