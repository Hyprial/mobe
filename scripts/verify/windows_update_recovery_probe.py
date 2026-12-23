#!/usr/bin/env python3
# Probe: measure failed 0.5.6.2 update damage on Windows, test recovery paths,
# verify the clean stop-install-start user workaround, and verify whether the
# newer internal build's staged `--force` file replacement works on Windows.
# - Reuses helpers from scripts/verify/autoupdate_probe.py and
#   scripts/verify/manual_update_probe.py without growing autoupdate_probe.py.
# - Always runs the installer extracted from tag v0.5.6.2 with PSMODULEPATH
#   removed.
# - Three standalone cases (`--case damage | clean-path | new-version`):
#   1. `damage`: installs 0.5.6.2, runs `mobe daemon upgrade --json`, snapshots
#      the tool folder and OS process liveness, tests Recovery a (installer
#      while old daemon runs) and Recovery b (kill old pid then installer, only
#      if a failed), then `mobe daemon start --json` on the same home and
#      checks whether `settings.json` is byte-identical (via unprinted hash).
#   2. `clean-path`: 0.5.6.2 with running daemon -> `mobe daemon stop --json`
#      -> installer with `MOBE_TRACK=internal` -> `mobe daemon start --json`.
#   3. `new-version`: installs public internal build directly, starts daemon,
#      runs `mobe daemon upgrade --force --json`, snapshots before/after and
#      checks `mobe version --json` and daemon restart (proves file replacement
#      only, not a version change).
# - Public output discipline: never prints environment variables, raw stdout or
#   stderr, local paths, hashes of user files, or raw/redacted log files.
"""Windows update damage, recovery, clean-path, and new-version probes."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap
import manual_update_probe as mp

UPGRADE_TIMEOUT_SECONDS = 10 * 60.0
POST_WAIT_TIMEOUT_SECONDS = 2 * 60.0
POST_POLL_INTERVAL_SECONDS = 10.0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5


def _is_pid_alive(pid: Any) -> bool | None:
    if type(pid) is not int or pid <= 0:
        return None
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        import os

        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kill_pid(pid: Any, env: dict[str, str]) -> dict[str, Any]:
    if type(pid) is not int or pid <= 0:
        return {"attempted": False, "aliveAfter": None}
    if not _is_pid_alive(pid):
        return {"attempted": False, "aliveAfter": False}
    if sys.platform == "win32":
        res = ap._run_cmd(["taskkill", "/PID", str(pid), "/T", "/F"], env=env, timeout=30.0)
        rc, timed_out = res.returncode, res.timed_out
    else:
        import os
        import signal

        try:
            os.kill(pid, signal.SIGKILL)
            rc, timed_out = 0, False
        except OSError:
            rc, timed_out = 1, False
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and _is_pid_alive(pid):
        time.sleep(0.25)
    return {"attempted": True, "returncode": rc, "timedOut": timed_out, "aliveAfter": _is_pid_alive(pid)}


def _count_files(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    return sum(1 for item in directory.rglob("*") if item.is_file())


def _tool_python_path(tool_dir: Path) -> Path:
    return tool_dir / "mobe" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _take_snapshot(mobe_bin: Path, tool_dir: Path, daemon_pid: Any) -> dict[str, Any]:
    return {
        "mobeExeExists": mobe_bin.is_file(),
        "toolPythonExists": _tool_python_path(tool_dir).is_file(),
        "toolFileCount": _count_files(tool_dir / "mobe"),
        "daemonPidAlive": _is_pid_alive(daemon_pid),
    }


def _file_digest(path: Path) -> bytes | None:
    try:
        return hashlib.sha256(path.read_bytes()).digest()
    except OSError:
        return None


def _safe_run_cmd(argv: list[str], *, env: dict[str, str], timeout: float = ap.COMMAND_TIMEOUT_SECONDS) -> ap.CmdResult:
    try:
        return ap._run_cmd(argv, env=env, timeout=timeout)
    except OSError as error:
        return ap.CmdResult(returncode=127, stdout="", stderr=type(error).__name__, timed_out=False)


def _safe_mobe_json(mobe_bin: Path, args: list[str], *, env: dict[str, str], timeout: float = ap.COMMAND_TIMEOUT_SECONDS) -> tuple[ap.CmdResult, dict[str, Any] | None]:
    res = _safe_run_cmd([str(mobe_bin), *args], env=env, timeout=timeout)
    return res, ap._parse_last_json_object(res.stdout)


def _last_stderr_line(stderr: str) -> str | None:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return ap._sanitize_free_text(lines[-1]) if lines else None


def _extract_install_line(stdout: str, stderr: str) -> str | None:
    for stream in (stderr, stdout):
        for line in reversed(stream.splitlines()):
            if "mobe install:" in line:
                return ap._sanitize_free_text(line.strip())
    return None


def _run_tag_installer(
    repo_root: Path, base_env: dict[str, str], *, track: str, uninstall_first: bool = False
) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    uv_path, tool_bin_dir, tool_dir = ap._resolve_uv_paths(base_env)
    env = ap._prepend_path(base_env, [tool_bin_dir, uv_path.parent])
    if uninstall_first:
        ap._receipt_path(env).unlink(missing_ok=True)
        ap._run_cmd([str(uv_path), "tool", "uninstall", "mobe"], env=env, timeout=60.0)

    install_env = {**env, "MOBE_TRACK": track, "MOBE_DL_BASE": ap.DEFAULT_INSTALL_BASE}
    if sys.platform == "win32":
        install_env = {k: v for k, v in install_env.items() if k.upper() != "PSMODULEPATH"}
    with tempfile.TemporaryDirectory(prefix="mobe-installer-0562-") as raw_tmp:
        installer = ap._extract_tag_installer(repo_root, Path(raw_tmp))
        if sys.platform == "win32":
            shell = shutil.which("powershell") or shutil.which("pwsh")
            if not shell:
                return False, None, None, {"ok": False, "returncode": 127, "code": "powershell_missing"}
            argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer)]
        else:
            argv = ["sh", str(installer)]
        completed = ap._run_cmd(argv, env=install_env, timeout=ap.INSTALL_TIMEOUT_SECONDS)

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode, "timedOut": completed.timed_out}
    if (install_line := _extract_install_line(completed.stdout, completed.stderr)) is not None:
        info["installLine"] = install_line
    if completed.returncode != 0:
        return False, None, None, info
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    if not mobe_bin.is_file():
        found = shutil.which("mobe", path=env.get("PATH"))
        if not found:
            info.update(ok=False, code="mobe_executable_missing")
            return False, None, None, info
        mobe_bin = Path(found)
    return True, mobe_bin, tool_dir, info


def _build_cli_env(base_env: dict[str, str], mobe_home: Path) -> tuple[dict[str, str], Path]:
    uv_path, tool_bin_dir, tool_dir = ap._resolve_uv_paths(base_env)
    cli_env = ap._prepend_path(base_env, [tool_bin_dir, uv_path.parent])
    cli_env.update({
        "MOBE_HOME": str(mobe_home),
        "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_USAGE_DISABLE": "1",
        "MOBE_OWNER": "probe",
        "MOBE_SERVICE_AUTOINSTALL": "0",
        "MOBE_DL_BASE": ap.DEFAULT_INSTALL_BASE,
    })
    cli_env.pop("HARNESS_STATE_DIR", None)
    cli_env.pop("HARNESS_SOCKET_PATH", None)
    return cli_env, tool_dir


def _evaluate_damage_result(
    *,
    upgrade_cmd: dict[str, Any],
    snapshot_after_upgrade: dict[str, Any],
    version_after_upgrade: dict[str, Any],
    recovery_a_ok: bool,
    recovery_b_ok: bool,
    final_daemon: dict[str, Any],
    final_version: dict[str, Any] | None,
    target_version: str,
    settings_unchanged: bool,
) -> dict[str, Any]:
    damaged = (
        version_after_upgrade.get("returncode") != 0
        or not snapshot_after_upgrade.get("mobeExeExists")
        or not snapshot_after_upgrade.get("toolPythonExists")
    )
    served_target = final_daemon.get("running") is True and final_daemon.get("version") == target_version
    cli_target = isinstance(final_version, dict) and final_version.get("packageVersion") == target_version
    if recovery_a_ok and served_target and cli_target:
        recovered_by = "a"
    elif recovery_b_ok and served_target and cli_target:
        recovered_by = "b"
    else:
        recovered_by = "none"

    upgrade_ok = upgrade_cmd.get("returncode") == 0 and upgrade_cmd.get("ok") is True and upgrade_cmd.get("upgraded") is True
    if not damaged and upgrade_ok and served_target:
        return {
            "status": "PASS",
            "damaged": False,
            "recoveredBy": "none",
            "settingsUnchanged": settings_unchanged,
            "reason": f"0.5.6.2 manual upgrade succeeded cleanly to {target_version} without damage",
        }
    if recovered_by in ("a", "b") and settings_unchanged:
        return {
            "status": "PASS",
            "damaged": damaged,
            "recoveredBy": recovered_by,
            "settingsUnchanged": True,
            "reason": f"damaged={damaged}; recovered by {recovered_by} to {target_version} with settings.json unchanged",
        }
    parts = [f"damaged={damaged}", f"recoveredBy={recovered_by}", f"settingsUnchanged={settings_unchanged}"]
    if recovery_a_ok and not served_target:
        parts.append(f"recovery a installed target but daemon start served {final_daemon.get('version')}")
    elif recovery_b_ok and not served_target:
        parts.append(f"recovery b installed target but daemon start served {final_daemon.get('version')}")
    return {
        "status": "FAIL",
        "damaged": damaged,
        "recoveredBy": recovered_by,
        "settingsUnchanged": settings_unchanged,
        "failedStep": "recovery",
        "reason": "; ".join(parts),
    }


def _evaluate_clean_path_result(
    *,
    stop_ok: bool,
    installer_ok: bool,
    start_ok: bool,
    final_version: dict[str, Any] | None,
    final_receipt: dict[str, Any] | None,
    final_daemon: dict[str, Any],
    initial_pid: Any,
    initial_epoch: Any,
    target_version: str,
    target_sha256: str,
    settings_unchanged: bool,
) -> dict[str, Any]:
    cli_ok = isinstance(final_version, dict) and final_version.get("packageVersion") == target_version
    receipt_ok = (
        isinstance(final_receipt, dict)
        and final_receipt.get("version") == target_version
        and final_receipt.get("sha256") == target_sha256
        and final_receipt.get("track") == "internal"
    )
    new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
    different_process = (
        isinstance(new_pid, int) and new_pid > 0 and new_pid != initial_pid
        and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
    )
    daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target_version and different_process
    checks = {
        "daemonStopped": stop_ok,
        "installerSucceeded": installer_ok,
        "cliVersionMatchesTarget": cli_ok,
        "receiptMatchesTarget": receipt_ok,
        "daemonStarted": start_ok,
        "differentDaemonServesTarget": daemon_ok,
        "settingsUnchanged": settings_unchanged,
    }
    failed = [name for name, ok in checks.items() if not ok]
    if not failed:
        return {
            "status": "PASS",
            "checks": checks,
            "failedChecks": [],
            "reason": f"stop -> install -> start moved {ap.BASELINE_VERSION} -> {target_version} on the same home (pid {initial_pid} -> {new_pid})",
        }
    return {
        "status": "FAIL",
        "checks": checks,
        "failedChecks": failed,
        "failedStep": "clean_path",
        "reason": f"clean-path failed; failed checks: {', '.join(failed)}",
    }


def _evaluate_new_version_result(
    *,
    force_cmd: dict[str, Any],
    snapshot_after: dict[str, Any],
    final_version: dict[str, Any] | None,
    final_receipt: dict[str, Any] | None,
    final_daemon: dict[str, Any],
    initial_pid: Any,
    initial_epoch: Any,
    target_version: str,
    target_sha256: str,
) -> dict[str, Any]:
    cmd_ok = force_cmd.get("returncode") == 0 and force_cmd.get("ok") is True and force_cmd.get("upgraded") is True
    cli_ok = isinstance(final_version, dict) and final_version.get("packageVersion") == target_version
    receipt_ok = (
        isinstance(final_receipt, dict)
        and final_receipt.get("version") == target_version
        and final_receipt.get("sha256") == target_sha256
    )
    files_ok = bool(snapshot_after.get("mobeExeExists")) and bool(snapshot_after.get("toolPythonExists"))
    new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
    different_process = (
        isinstance(new_pid, int) and new_pid > 0 and new_pid != initial_pid
        and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
    )
    daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target_version and different_process
    checks = {
        "commandSucceeded": cmd_ok,
        "filesIntact": files_ok,
        "cliVersionWorks": cli_ok,
        "receiptMatchesTarget": receipt_ok,
        "differentDaemonServesTarget": daemon_ok,
    }
    failed = [name for name, ok in checks.items() if not ok]
    caveat = "proves same-wheel file replacement only, not a version change"
    if not failed:
        return {
            "status": "PASS",
            "checks": checks,
            "failedChecks": [],
            "reason": f"new-version --force reinstall succeeded on {target_version} (pid {initial_pid} -> {new_pid}); {caveat}",
        }
    verdict: dict[str, Any] = {
        "status": "FAIL",
        "checks": checks,
        "failedChecks": failed,
        "failedStep": "force_upgrade" if not cmd_ok else "verify_after_force_upgrade",
        "exitCode": force_cmd.get("returncode"),
        "reason": f"new-version --force reinstall failed ({caveat}); failed checks: {', '.join(failed)}",
    }
    if isinstance(force_cmd.get("code"), str) and force_cmd["code"]:
        verdict["errorCode"] = force_cmd["code"]
    return verdict


def _base_record(case_id: str, target: ap.TargetWheel) -> dict[str, Any]:
    return {
        "case": case_id,
        "platform": sys.platform,
        "arch": platform.machine(),
        "status": "FAIL",
        "reason": "",
        "target": {"track": target.track, "source": "public", "version": target.version, "wheel": target.name, "sha256": target.sha256},
        "times": {"caseStartedAt": ap._utc_now_iso()},
    }


def _recheck_target(result: dict[str, Any], target: ap.TargetWheel) -> None:
    try:
        end_target = ap._fetch_target_wheel(target.dl_base, target.track)
    except Exception as error:
        result["targetAfterError"] = type(error).__name__
        return
    result["targetAfter"] = {"version": end_target.version, "wheel": end_target.name, "sha256": end_target.sha256}
    if result["status"] != "PASS" and (end_target.version, end_target.sha256) != (target.version, target.sha256):
        result.update(status="VOID", failedStep="target_recheck", reason=f"target changed during run: {target.version} -> {end_target.version}")


def _run_damage_case(repo_root: Path, target: ap.TargetWheel, step_box: dict[str, str]) -> dict[str, Any]:
    result = _base_record("damage", target)
    if target.version == ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="target_check", reason=f"target offers {target.version}, same as baseline")
        return result

    base_env = ap._clean_base_env()
    step_box["step"] = "install_baseline"
    ok_base, mobe_bin, tool_dir, result["baselineInstall"] = _run_tag_installer(repo_root, base_env, track="stable", uninstall_first=True)
    if not ok_base or mobe_bin is None or tool_dir is None:
        result.update(status="VOID", failedStep="install_baseline", exitCode=result["baselineInstall"].get("returncode"), reason="failed to install 0.5.6.2")
        return result

    mobe_home = ap._make_fresh_mobe_home("damage")
    state_dir = mobe_home / "state"
    cli_env, tool_dir = _build_cli_env(base_env, mobe_home)

    step_box["step"] = "initial_version"
    v_res, v_before = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
    result["initialVersion"] = ap._project_version(v_before, v_res)
    if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="initial_version", exitCode=v_res.returncode, reason="installed version is not 0.5.6.2")
        return result

    step_box["step"] = "set_track"
    t_res, t_payload = ap._run_mobe_json(mobe_bin, ["config", "set", "updateTrack", "internal", "--json"], env=cli_env)
    result["setTrack"] = ap._project_config_set(t_payload, t_res)
    if t_res.returncode != 0 or not isinstance(t_payload, dict) or t_payload.get("value") != "internal":
        result.update(status="FAIL", failedStep="set_track", exitCode=t_res.returncode, reason="mobe config set updateTrack internal failed")
        return result

    init_attempted = False
    initial_pid: Any = None
    try:
        step_box["step"] = "init"
        init_attempted = True
        i_res, i_payload = ap._run_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=cli_env, timeout=180.0)
        result["initResult"] = ap._project_init(i_payload, i_res)
        if i_res.returncode != 0 or not isinstance(i_payload, dict):
            result.update(status="FAIL", failedStep="init", exitCode=i_res.returncode, reason="mobe init failed")
            return result

        step_box["step"] = "initial_daemon_status"
        st_res, st_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = ap._extract_daemon_info(st_payload)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True:
            result.update(status="FAIL", failedStep="initial_daemon_status", exitCode=st_res.returncode, reason="initial daemon not serving")
            return result
        initial_pid = initial_daemon.get("pid")
        settings_path = mobe_home / "settings.json"
        settings_before = _file_digest(settings_path)
        result["settingsPresentBefore"] = settings_before is not None

        step_box["step"] = "snapshot_before"
        result["snapshotBefore"] = _take_snapshot(mobe_bin, tool_dir, initial_pid)

        step_box["step"] = "manual_upgrade"
        u_started = time.monotonic()
        u_res, u_payload = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=UPGRADE_TIMEOUT_SECONDS)
        result["times"]["manualUpgradeElapsedSec"] = round(time.monotonic() - u_started, 2)
        upgrade_cmd = mp._project_manual_upgrade(u_payload, u_res)
        result["manualUpgrade"] = upgrade_cmd

        step_box["step"] = "snapshot_after_upgrade"
        snap_after = _take_snapshot(mobe_bin, tool_dir, initial_pid)
        result["snapshotAfterUpgrade"] = snap_after

        step_box["step"] = "version_after_upgrade"
        va_res = _safe_run_cmd([str(mobe_bin), "version", "--json"], env=cli_env, timeout=30.0)
        va_payload = ap._parse_last_json_object(va_res.stdout)
        ver_after: dict[str, Any] = {
            "returncode": va_res.returncode,
            "timedOut": va_res.timed_out,
            "packageVersion": va_payload.get("packageVersion") if isinstance(va_payload, dict) else None,
        }
        if (last_err := _last_stderr_line(va_res.stderr)) is not None:
            ver_after["lastStderrLine"] = last_err
        result["versionAfterUpgrade"] = ver_after

        recovery_a_ok = False
        if snap_after.get("daemonPidAlive") is True:
            step_box["step"] = "recovery_a"
            a_ok, a_bin, a_tool, a_info = _run_tag_installer(repo_root, base_env, track="internal", uninstall_first=False)
            if a_bin is not None:
                mobe_bin = a_bin
            if a_tool is not None:
                tool_dir = a_tool
            a_snap = _take_snapshot(mobe_bin, tool_dir, initial_pid)
            av_res, av_payload = _safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            av_proj = ap._project_version(av_payload, av_res)
            recovery_a_ok = a_ok and av_res.returncode == 0 and av_proj.get("packageVersion") == target.version
            result["recoveryA"] = {**a_info, "snapshot": a_snap, "versionCheck": av_proj}
        else:
            result["recoveryA"] = {"skipped": True, "reason": "old daemon pid not alive"}

        recovery_b_ok = False
        if not recovery_a_ok:
            step_box["step"] = "recovery_b"
            kill_info = _kill_pid(initial_pid, base_env)
            b_ok, b_bin, b_tool, b_info = _run_tag_installer(repo_root, base_env, track="internal", uninstall_first=False)
            if b_bin is not None:
                mobe_bin = b_bin
            if b_tool is not None:
                tool_dir = b_tool
            b_snap = _take_snapshot(mobe_bin, tool_dir, initial_pid)
            bv_res, bv_payload = _safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            bv_proj = ap._project_version(bv_payload, bv_res)
            recovery_b_ok = b_ok and bv_res.returncode == 0 and bv_proj.get("packageVersion") == target.version
            result["recoveryB"] = {"killOldDaemon": kill_info, **b_info, "snapshot": b_snap, "versionCheck": bv_proj}

        step_box["step"] = "daemon_start_after_recovery"
        ds_res, ds_payload = _safe_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=cli_env, timeout=120.0)
        result["daemonStart"] = ap._project_init(ds_payload, ds_res)
        fst_res, fst_payload = _safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        final_daemon = ap._extract_daemon_info(fst_payload) if fst_res.returncode == 0 else {"running": False}
        fv_res, fv_payload = _safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        final_version = ap._project_version(fv_payload, fv_res) if fv_res.returncode == 0 else None
        settings_after = _file_digest(settings_path)
        settings_unchanged = settings_before == settings_after
        result.update(
            finalDaemon=final_daemon,
            finalVersion=final_version,
            finalReceipt=ap._project_receipt(ap._read_json_file(ap._receipt_path(cli_env))),
            settingsPresentAfter=settings_after is not None,
        )
        verdict = _evaluate_damage_result(
            upgrade_cmd=upgrade_cmd,
            snapshot_after_upgrade=snap_after,
            version_after_upgrade=ver_after,
            recovery_a_ok=recovery_a_ok,
            recovery_b_ok=recovery_b_ok,
            final_daemon=final_daemon,
            final_version=final_version,
            target_version=target.version,
            settings_unchanged=settings_unchanged,
        )
        result.update(verdict)
        step_box["step"] = "target_recheck"
        _recheck_target(result, target)
        return result
    finally:
        if init_attempted:
            _safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
            if _is_pid_alive(initial_pid):
                _kill_pid(initial_pid, base_env)
            if result["status"] != "PASS":
                result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)


def _run_clean_path_case(repo_root: Path, target: ap.TargetWheel, step_box: dict[str, str]) -> dict[str, Any]:
    result = _base_record("clean-path", target)
    if target.version == ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="target_check", reason=f"target offers {target.version}, same as baseline")
        return result

    base_env = ap._clean_base_env()
    step_box["step"] = "install_baseline"
    ok_base, mobe_bin, tool_dir, result["baselineInstall"] = _run_tag_installer(repo_root, base_env, track="stable", uninstall_first=True)
    if not ok_base or mobe_bin is None or tool_dir is None:
        result.update(status="VOID", failedStep="install_baseline", exitCode=result["baselineInstall"].get("returncode"), reason="failed to install 0.5.6.2")
        return result

    mobe_home = ap._make_fresh_mobe_home("clean")
    state_dir = mobe_home / "state"
    cli_env, tool_dir = _build_cli_env(base_env, mobe_home)

    step_box["step"] = "initial_version"
    v_res, v_before = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
    result["initialVersion"] = ap._project_version(v_before, v_res)
    if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="initial_version", exitCode=v_res.returncode, reason="installed version is not 0.5.6.2")
        return result

    init_attempted = False
    initial_pid: Any = None
    try:
        step_box["step"] = "init"
        init_attempted = True
        i_res, i_payload = ap._run_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=cli_env, timeout=180.0)
        result["initResult"] = ap._project_init(i_payload, i_res)
        if i_res.returncode != 0 or not isinstance(i_payload, dict):
            result.update(status="FAIL", failedStep="init", exitCode=i_res.returncode, reason="mobe init failed")
            return result

        step_box["step"] = "initial_daemon_status"
        st_res, st_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = ap._extract_daemon_info(st_payload)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True:
            result.update(status="FAIL", failedStep="initial_daemon_status", exitCode=st_res.returncode, reason="initial daemon not serving")
            return result
        initial_pid = initial_daemon.get("pid")
        settings_path = mobe_home / "settings.json"
        settings_before = _file_digest(settings_path)

        step_box["step"] = "daemon_stop"
        stop_res, stop_payload = ap._run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=60.0)
        stop_deadline = time.monotonic() + 10.0
        while time.monotonic() < stop_deadline and _is_pid_alive(initial_pid):
            time.sleep(0.25)
        result["daemonStop"] = {
            **ap._project_or_rc(stop_payload, stop_res, ("ok", "stopped", "code")),
            "returncode": stop_res.returncode,
            "daemonPidAliveAfterStop": _is_pid_alive(initial_pid),
        }

        step_box["step"] = "install_internal"
        inst_ok, new_bin, new_tool, inst_info = _run_tag_installer(repo_root, base_env, track="internal", uninstall_first=False)
        if new_bin is not None:
            mobe_bin = new_bin
        if new_tool is not None:
            tool_dir = new_tool
        result["installerInternal"] = inst_info

        step_box["step"] = "daemon_start"
        ds_res, ds_payload = ap._run_mobe_json(mobe_bin, ["daemon", "start", "--json"], env=cli_env, timeout=120.0)
        result["daemonStart"] = ap._project_init(ds_payload, ds_res)
        fst_res, fst_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        final_daemon = ap._extract_daemon_info(fst_payload) if fst_res.returncode == 0 else {"running": False}
        fv_res, fv_payload = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        final_version = ap._project_version(fv_payload, fv_res) if fv_res.returncode == 0 else None
        final_receipt = ap._project_receipt(ap._read_json_file(ap._receipt_path(cli_env)))
        settings_unchanged = settings_before == _file_digest(settings_path)
        result.update(finalDaemon=final_daemon, finalVersion=final_version, finalReceipt=final_receipt, settingsUnchanged=settings_unchanged)

        verdict = _evaluate_clean_path_result(
            stop_ok=stop_res.returncode == 0 and (isinstance(stop_payload, dict) and stop_payload.get("ok") is True),
            installer_ok=inst_ok,
            start_ok=ds_res.returncode == 0,
            final_version=final_version,
            final_receipt=final_receipt,
            final_daemon=final_daemon,
            initial_pid=initial_pid,
            initial_epoch=initial_daemon.get("epoch"),
            target_version=target.version,
            target_sha256=target.sha256,
            settings_unchanged=settings_unchanged,
        )
        result.update(verdict)
        step_box["step"] = "target_recheck"
        _recheck_target(result, target)
        return result
    finally:
        if init_attempted:
            _safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
            if _is_pid_alive(initial_pid):
                _kill_pid(initial_pid, base_env)
            if result["status"] != "PASS":
                result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)


def _run_new_version_case(repo_root: Path, target: ap.TargetWheel, step_box: dict[str, str]) -> dict[str, Any]:
    result = _base_record("new-version", target)
    base_env = ap._clean_base_env()

    step_box["step"] = "install_internal"
    ok_inst, mobe_bin, tool_dir, result["initialInstall"] = _run_tag_installer(repo_root, base_env, track="internal", uninstall_first=True)
    if not ok_inst or mobe_bin is None or tool_dir is None:
        result.update(status="VOID", failedStep="install_internal", exitCode=result["initialInstall"].get("returncode"), reason="failed to install public internal build")
        return result

    mobe_home = ap._make_fresh_mobe_home("newver")
    state_dir = mobe_home / "state"
    cli_env, tool_dir = _build_cli_env(base_env, mobe_home)

    step_box["step"] = "initial_version"
    v_res, v_before = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
    result["initialVersion"] = ap._project_version(v_before, v_res)
    if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != target.version:
        result.update(status="VOID", failedStep="initial_version", exitCode=v_res.returncode, reason=f"installed internal version does not match {target.version}")
        return result

    init_attempted = False
    initial_pid: Any = None
    try:
        step_box["step"] = "init"
        init_attempted = True
        i_res, i_payload = ap._run_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=cli_env, timeout=180.0)
        result["initResult"] = ap._project_init(i_payload, i_res)
        if i_res.returncode != 0 or not isinstance(i_payload, dict):
            result.update(status="FAIL", failedStep="init", exitCode=i_res.returncode, reason="mobe init failed")
            return result

        step_box["step"] = "initial_daemon_status"
        st_res, st_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = ap._extract_daemon_info(st_payload)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True:
            result.update(status="FAIL", failedStep="initial_daemon_status", exitCode=st_res.returncode, reason="initial daemon not serving")
            return result
        initial_pid = initial_daemon.get("pid")
        initial_epoch = initial_daemon.get("epoch")

        step_box["step"] = "snapshot_before"
        result["snapshotBefore"] = _take_snapshot(mobe_bin, tool_dir, initial_pid)

        step_box["step"] = "force_upgrade"
        u_started = time.monotonic()
        u_res, u_payload = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "--force", "--json"], env=cli_env, timeout=UPGRADE_TIMEOUT_SECONDS)
        result["times"]["forceUpgradeElapsedSec"] = round(time.monotonic() - u_started, 2)
        force_cmd = mp._project_manual_upgrade(u_payload, u_res)
        result["forceUpgrade"] = force_cmd

        step_box["step"] = "verify_after_force_upgrade"
        deadline = time.monotonic() + POST_WAIT_TIMEOUT_SECONDS
        final_version: dict[str, Any] | None = None
        final_daemon: dict[str, Any] = {}
        final_receipt: dict[str, Any] | None = None
        snap_after: dict[str, Any] = {}
        verdict: dict[str, Any] = {}
        while True:
            snap_after = _take_snapshot(mobe_bin, tool_dir, initial_pid)
            fv_res, fv_payload = _safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            if fv_res.returncode == 0 and isinstance(fv_payload, dict):
                final_version = ap._project_version(fv_payload, fv_res)
            else:
                final_version = {"ok": False, "returncode": fv_res.returncode, "timedOut": fv_res.timed_out}
            fd_res, fd_payload = _safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
            final_daemon = ap._extract_daemon_info(fd_payload) if fd_res.returncode == 0 and isinstance(fd_payload, dict) else {"running": False}
            final_receipt = ap._project_receipt(ap._read_json_file(ap._receipt_path(cli_env)))
            verdict = _evaluate_new_version_result(
                force_cmd=force_cmd,
                snapshot_after=snap_after,
                final_version=final_version,
                final_receipt=final_receipt,
                final_daemon=final_daemon,
                initial_pid=initial_pid,
                initial_epoch=initial_epoch,
                target_version=target.version,
                target_sha256=target.sha256,
            )
            if verdict["status"] == "PASS" or not verdict["checks"]["commandSucceeded"] or time.monotonic() >= deadline:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(POST_POLL_INTERVAL_SECONDS, remaining))

        result.update(snapshotAfter=snap_after, finalVersion=final_version, finalDaemon=final_daemon, finalReceipt=final_receipt)
        result.update(verdict)
        step_box["step"] = "target_recheck"
        _recheck_target(result, target)
        return result
    finally:
        if init_attempted:
            _safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
            if _is_pid_alive(initial_pid):
                _kill_pid(initial_pid, base_env)
            if result["status"] != "PASS":
                result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe Windows update damage, recovery, clean-path, and new-version force upgrade.")
    parser.add_argument("--case", required=True, choices=("damage", "clean-path", "new-version"), help="Which Windows case to run.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")

    step_box = {"step": "fetch_target"}
    try:
        target = ap._fetch_target_wheel(ap.DEFAULT_INSTALL_BASE, ap.DEFAULT_TARGET_TRACK)
    except Exception as error:
        outcome = {
            "case": args.case, "platform": sys.platform, "arch": platform.machine(), "status": "VOID",
            "failedStep": "fetch_target", "errorType": type(error).__name__,
            "reason": f"failed to read target SHA256SUMS ({type(error).__name__})",
            "times": {"caseStartedAt": ap._utc_now_iso()},
        }
        ap._append_result(results_path, outcome)
        ap._write_summary([outcome])
        return 1

    runners = {
        "damage": _run_damage_case,
        "clean-path": _run_clean_path_case,
        "new-version": _run_new_version_case,
    }
    try:
        outcome = runners[args.case](repo_root, target, step_box)
    except Exception as error:
        outcome = {
            "case": args.case, "platform": sys.platform, "arch": platform.machine(), "status": "FAIL",
            "failedStep": step_box["step"], "errorType": type(error).__name__,
            "reason": f"unexpected {type(error).__name__} at step {step_box['step']}",
            "times": {"caseStartedAt": ap._utc_now_iso()},
        }
    ap._append_result(results_path, outcome)
    ap._write_summary([outcome])
    return 0 if outcome.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
