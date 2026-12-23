#!/usr/bin/env python3
# Probe: prove the exact PowerShell 5.1 commands we plan to give Windows users
# (both before and after a broken 0.5.6.2 update) and measure scheduled-update
# failure damage plus strict data integrity.
# - Reuses helpers from autoupdate_probe.py, manual_update_probe.py, and
#   windows_update_recovery_probe.py without modifying them.
# - Four matrix cases (`--case scheduled-damage | steps-safe-clean |
#   steps-safe-with-agent | steps-recover`):
#   1. `scheduled-damage`: 0.5.6.2 + settings.json + extra tool-folder process +
#      unrelated Python process -> let the scheduled 15:17 update fail ->
#      before/after inventory, processes, `mobe version` -> literal 2b recovery
#      -> strict data integrity check.
#   2a. `steps-safe-clean` & `steps-safe-with-agent`: literal 2a commands in one
#       Windows PowerShell 5.1 session (`mobe daemon stop`, public installer
#       from https://dl.hyprial.com/install.ps1 with MOBE_TRACK=internal,
#       `mobe daemon start`), once without and once with an extra tool-folder
#       process (recording exact damage if it fails).
#   2b. `steps-recover`: break 0.5.6.2 via manual update first, then run literal
#       2b commands in one Windows PowerShell 5.1 session (recording matched
#       processes before, surviving tool-folder/child processes after, unrelated
#       Python survival, smallest corrected fallback if literal 2b missed
#       anything, and strict data integrity check).
# - Strict data integrity: `dataIntact` is True only when every compared item
#   (settings.json, identity/node file, SQLite database) existed before AND is
#   intact after; otherwise None (`null`) with `dataIntactReason` when a
#   precondition was absent, or False when data changed/corrupted/missing.
# - Public output discipline: named fields only, no env printed, no raw
#   stdout/stderr, no command lines, no absolute paths, no hashes printed.
"""Windows user-steps (2a/2b) and scheduled-failure damage probe."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap
import manual_update_probe as mp
import windows_update_recovery_probe as wr

SCHEDULE_WAIT_SECONDS = 12 * 60.0
POLL_INTERVAL_SECONDS = 3.0
PS_SESSION_TIMEOUT_SECONDS = 10 * 60.0
LITERAL_2B_STOP = (
    "Get-CimInstance Win32_Process | "
    "Where-Object { $_.Name -in 'python.exe','pythonw.exe','mobe.exe' "
    "-and $_.CommandLine -match 'mobe\\.cli|[\\\\/]tools[\\\\/]mobe[\\\\/]' } | "
    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
)
CORRECTED_2B_STOP = (
    "$all = Get-CimInstance Win32_Process; "
    "$roots = @($all | Where-Object { "
    "($_.Name -in 'python.exe','pythonw.exe','mobe.exe') -and "
    "($_.ExecutablePath -match '[\\\\/]tools[\\\\/]mobe[\\\\/]' -or "
    "$_.CommandLine -match 'mobe\\.cli|[\\\\/]tools[\\\\/]mobe[\\\\/]') "
    "} | Select-Object -ExpandProperty ProcessId); "
    "$kids = @($all | Where-Object { $roots -contains $_.ParentProcessId } | Select-Object -ExpandProperty ProcessId); "
    "@($roots + $kids | Sort-Object -Unique) | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }"
)


def _ps51_exe() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


def _normal_user_ps_env(cli_env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in cli_env.items() if k.upper() != "PSMODULEPATH"}


def _run_ps51_steps(
    commands: list[str], *, env: dict[str, str], timeout: float = PS_SESSION_TIMEOUT_SECONDS, cim_after_step_index: int | None = None
) -> dict[str, Any]:
    shell = _ps51_exe()
    if not shell:
        return {"ok": False, "returncode": 127, "code": "powershell_missing", "stepExitCodes": []}
    with tempfile.TemporaryDirectory(prefix="mobe-ps51-") as raw_tmp:
        tmp = Path(raw_tmp)
        script_path = tmp / "steps.ps1"
        rc_path = tmp / "rcs.json"
        cim_path = tmp / "cim-after.json"
        lines = ["$rcs = @()"]
        for idx, cmd in enumerate(commands):
            lines.append("$global:LASTEXITCODE = 0")
            lines.append("$stepOk = $true")
            lines.append("try {")
            lines.append(cmd)
            lines.append("} catch {")
            lines.append("  $stepOk = $false")
            lines.append("  Write-Error $_.Exception.Message")
            lines.append("}")
            lines.append("$rc = if (-not $stepOk -and $LASTEXITCODE -eq 0) { 1 } else { [int]$LASTEXITCODE }")
            lines.append("$rcs += $rc")
            lines.append(f"@{{ stepExitCodes = $rcs }} | ConvertTo-Json -Compress | Set-Content -LiteralPath '{rc_path}' -Encoding UTF8")
            if cim_after_step_index == idx:
                lines.append(
                    f"Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine "
                    f"| ConvertTo-Json -Compress | Set-Content -LiteralPath '{cim_path}' -Encoding UTF8"
                )
        script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        res = wr._safe_run_cmd([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)], env=_normal_user_ps_env(env), timeout=timeout)
        try:
            rc_doc = json.loads(rc_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            rc_doc = None
        cim_raw: list[Any] = []
        if cim_after_step_index is not None and cim_path.is_file():
            try:
                loaded = json.loads(cim_path.read_text(encoding="utf-8-sig"))
                cim_raw = [loaded] if isinstance(loaded, dict) else (loaded if isinstance(loaded, list) else [])
            except (OSError, ValueError):
                cim_raw = []
    step_rcs = rc_doc.get("stepExitCodes") if isinstance(rc_doc, dict) and isinstance(rc_doc.get("stepExitCodes"), list) else []
    if len(step_rcs) < len(commands) and res.returncode != 0:
        step_rcs = [*step_rcs, res.returncode]
    out: dict[str, Any] = {
        "ok": res.returncode == 0 and len(step_rcs) == len(commands) and all(code == 0 for code in step_rcs),
        "returncode": res.returncode,
        "timedOut": res.timed_out,
        "stepExitCodes": step_rcs,
    }
    if cim_after_step_index is not None:
        out["_cimAfterStopRows"] = cim_raw
    if (inst_line := wr._extract_install_line(res.stdout, res.stderr)) is not None:
        out["installLine"] = inst_line
    if (last_err := wr._last_stderr_line(res.stderr)) is not None:
        out["lastStderrLine"] = last_err
    return out


def _inspect_cim_processes(tool_mobe_dir: Path, env: dict[str, str], *, prior_tool_pids: set[int] | None = None) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"matchedByLiteral2b": [], "holdingToolFolder": []}
    shell = _ps51_exe()
    if not shell:
        return {"matchedByLiteral2b": [], "holdingToolFolder": []}
    ps = (
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine "
        "| ConvertTo-Json -Compress"
    )
    res = wr._safe_run_cmd([shell, "-NoProfile", "-Command", ps], env=_normal_user_ps_env(env), timeout=30.0)
    if res.returncode != 0 or not res.stdout.strip():
        return {"matchedByLiteral2b": [], "holdingToolFolder": []}
    try:
        parsed = json.loads(res.stdout)
    except ValueError:
        return {"matchedByLiteral2b": [], "holdingToolFolder": []}
    rows = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    return _classify_cim_rows(rows, tool_mobe_dir, prior_tool_pids=prior_tool_pids)


def _classify_cim_rows(rows: list[Any], tool_mobe_dir: Path, *, prior_tool_pids: set[int] | None = None) -> dict[str, Any]:
    import re

    cmd_re = re.compile(r"mobe\.cli|[\\/]tools[\\/]mobe[\\/]", re.IGNORECASE)
    root_norm = str(tool_mobe_dir.resolve()).replace("\\", "/").lower().rstrip("/") + "/"
    exe_in_tool_pids: set[int] = set(prior_tool_pids or ())
    parsed_rows: list[tuple[int, int | None, str, bool, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("ProcessId")
        ppid = row.get("ParentProcessId")
        name = row.get("Name") or ""
        exe = row.get("ExecutablePath") or ""
        cmdline = row.get("CommandLine") or ""
        if type(pid) is not int or not isinstance(name, str):
            continue
        in_tool = False
        if isinstance(exe, str) and exe:
            try:
                exe_norm = str(Path(exe).resolve()).replace("\\", "/").lower()
            except OSError:
                exe_norm = exe.replace("\\", "/").lower()
            in_tool = exe_norm.startswith(root_norm)
        if in_tool:
            exe_in_tool_pids.add(pid)
        parsed_rows.append((pid, ppid if type(ppid) is int else None, name, in_tool, cmdline if isinstance(cmdline, str) else ""))

    matched_2b: list[dict[str, Any]] = []
    holding: list[dict[str, Any]] = []
    for pid, ppid, name, in_tool, cmdline in parsed_rows:
        if name.lower() in ("python.exe", "pythonw.exe", "mobe.exe") and cmd_re.search(cmdline):
            matched_2b.append({"pid": pid, "name": name, "exeInToolFolder": in_tool, "parentPid": ppid})
        is_child = ppid is not None and ppid in exe_in_tool_pids and not in_tool
        if in_tool or is_child:
            holding.append({"pid": pid, "name": name, "exeInToolFolder": in_tool, "isChildOfToolProcess": is_child, "parentPid": ppid})
    matched_2b.sort(key=lambda r: r["pid"])
    holding.sort(key=lambda r: r["pid"])
    return {"matchedByLiteral2b": matched_2b, "holdingToolFolder": holding}


def _evaluate_strict_data_integrity(
    *, mobe_home: Path, before_digests: dict[str, bytes], settings_before: bytes | None, sqlite_before_count: int
) -> dict[str, Any]:
    after_digests = wr._snapshot_home_data(mobe_home)
    missing = sorted(set(before_digests) - set(after_digests))
    identity_keys = sorted(k for k in before_digests if "identity" in k.lower() or "node" in k.lower())
    identity_unchanged = all(after_digests.get(k) == before_digests[k] for k in identity_keys)
    settings_path = mobe_home / "settings.json"
    settings_existed_before = settings_before is not None
    settings_unchanged = settings_existed_before and settings_before == wr._file_digest(settings_path)
    settings_obj = ap._read_json_file(settings_path)
    fwd = settings_obj.get("forwarding") if isinstance(settings_obj, dict) else None
    setting_preserved = isinstance(fwd, dict) and fwd.get("mode") == "off"
    sqlite_checked, sqlite_ok = wr._check_sqlite_integrity(mobe_home)
    sqlite_all_ok = sqlite_checked == sqlite_ok and sqlite_checked >= sqlite_before_count

    unmet_preconditions: list[str] = []
    if not settings_existed_before:
        unmet_preconditions.append("settings.json did not exist before")
    if not identity_keys:
        unmet_preconditions.append("no identity/node file existed before")
    if sqlite_before_count == 0:
        unmet_preconditions.append("no SQLite database existed before")

    data_intact: bool | None
    reason: str | None = None
    if unmet_preconditions:
        data_intact = None
        reason = "; ".join(unmet_preconditions)
    else:
        data_intact = len(missing) == 0 and identity_unchanged and settings_unchanged and setting_preserved and sqlite_all_ok
        if not data_intact:
            bad = []
            if missing:
                bad.append(f"missingFiles={len(missing)}")
            if not identity_unchanged:
                bad.append("identityChanged")
            if not settings_unchanged or not setting_preserved:
                bad.append("settingsChanged")
            if not sqlite_all_ok:
                bad.append(f"sqliteOk={sqlite_ok}/{sqlite_checked}")
            reason = ", ".join(bad)

    return {
        "dataIntact": data_intact,
        "dataIntactReason": reason,
        "settingsExistedBefore": settings_existed_before,
        "settingsUnchanged": settings_unchanged,
        "settingPreserved": setting_preserved,
        "identityFilesBefore": len(identity_keys),
        "identityUnchanged": identity_unchanged if identity_keys else None,
        "sqliteBeforeCount": sqlite_before_count,
        "sqliteCheckedCount": sqlite_checked,
        "sqliteOkCount": sqlite_ok,
        "sqliteAllOk": sqlite_all_ok if sqlite_before_count > 0 else None,
        "homeFilesBeforeCount": len(before_digests),
        "homeFilesAfterCount": len(after_digests),
        "missingHomeFilesCount": len(missing),
        "missingHomeFiles": missing[:40],
    }


def _count_sqlite_files(mobe_home: Path) -> int:
    checked, _ = wr._check_sqlite_integrity(mobe_home)
    return checked


def _wait_for_scheduled_failure(state_dir: Path) -> tuple[bool, dict[str, Any] | None]:
    deadline = time.monotonic() + SCHEDULE_WAIT_SECONDS
    last_file = state_dir / "autoupdate-last.json"
    last_run: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        events = ap._find_scheduler_events(state_dir)
        last_run = ap._project_last_run(ap._read_json_file(last_file))
        if events.get("startedSchedule") is not None and bool(events.get("completed")) and isinstance(last_run, dict):
            return True, last_run
        if events.get("skipped") or events.get("failed"):
            return False, last_run
        time.sleep(POLL_INTERVAL_SECONDS)
    return False, last_run


def _spawn_sleeper(python_exe: Path, env: dict[str, str], duration_seconds: int = 3600) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [str(python_exe), "-c", f"import time; time.sleep({int(duration_seconds)})"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, text=True,
    )


def _terminate_proc(proc: subprocess.Popen[str] | None, env: dict[str, str]) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5.0)
    except Exception:
        wr._kill_pid(proc.pid, env)


def _run_2b_recovery_sequence(
    *,
    mobe_bin: Path,
    tool_dir: Path,
    cli_env: dict[str, str],
    base_env: dict[str, str],
    target: ap.TargetWheel,
    unrelated_pid: int | None,
) -> dict[str, Any]:
    tool_mobe = tool_dir / "mobe"
    before_cim = _inspect_cim_processes(tool_mobe, base_env)
    prior_pids = {row["pid"] for row in before_cim["holdingToolFolder"]}

    literal_cmds = [
        LITERAL_2B_STOP,
        "$env:MOBE_TRACK='internal'; irm https://dl.hyprial.com/install.ps1 | iex",
        "mobe daemon start",
    ]
    lit_session = _run_ps51_steps(literal_cmds, env=cli_env, cim_after_step_index=0)
    cim_after_stop_rows = lit_session.pop("_cimAfterStopRows", [])
    after_stop_cim = _classify_cim_rows(cim_after_stop_rows, tool_mobe, prior_tool_pids=prior_pids)
    unrelated_survived = wr._is_pid_alive(unrelated_pid)

    v_res, v_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
    ver_after = ap._project_version(v_payload, v_res)
    d_res, d_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
    daemon_after = ap._extract_daemon_info(d_payload) if d_res.returncode == 0 else {"running": False}
    receipt_after = ap._project_receipt(ap._read_json_file(ap._receipt_path(cli_env)))

    lit_recovered = (
        lit_session.get("ok") is True
        and ver_after.get("packageVersion") == target.version
        and daemon_after.get("running") is True
        and daemon_after.get("version") == target.version
    )
    report: dict[str, Any] = {
        "beforeStop": before_cim,
        "literalSession": lit_session,
        "afterLiteralStopHolding": after_stop_cim["holdingToolFolder"],
        "unrelatedPythonSurvived": unrelated_survived,
        "versionAfterLiteral": ver_after,
        "daemonAfterLiteral": daemon_after,
        "receiptAfterLiteral": receipt_after,
        "literalRecovered": lit_recovered,
    }
    if not lit_recovered or after_stop_cim["holdingToolFolder"]:
        report["literalMissed"] = {
            "remainingHoldingProcesses": after_stop_cim["holdingToolFolder"],
            "stepExitCodes": lit_session.get("stepExitCodes"),
        }
    if not lit_recovered:
        corr_cmds = [
            CORRECTED_2B_STOP,
            "$env:MOBE_TRACK='internal'; irm https://dl.hyprial.com/install.ps1 | iex",
            "mobe daemon start",
        ]
        corr_session = _run_ps51_steps(corr_cmds, env=cli_env, cim_after_step_index=0)
        corr_after_rows = corr_session.pop("_cimAfterStopRows", [])
        corr_after_cim = _classify_cim_rows(corr_after_rows, tool_mobe, prior_tool_pids=prior_pids)
        cv_res, cv_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        cver = ap._project_version(cv_payload, cv_res)
        cd_res, cd_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        cdaemon = ap._extract_daemon_info(cd_payload) if cd_res.returncode == 0 else {"running": False}
        creceipt = ap._project_receipt(ap._read_json_file(ap._receipt_path(cli_env)))
        corr_ok = (
            corr_session.get("ok") is True
            and cver.get("packageVersion") == target.version
            and cdaemon.get("running") is True
            and cdaemon.get("version") == target.version
        )
        report["correctedFallback"] = {
            "command": CORRECTED_2B_STOP,
            "session": corr_session,
            "afterCorrectedStopHolding": corr_after_cim["holdingToolFolder"],
            "unrelatedPythonStillSurvived": wr._is_pid_alive(unrelated_pid),
            "versionAfter": cver,
            "daemonAfter": cdaemon,
            "receiptAfter": creceipt,
            "recovered": corr_ok,
        }
    return report


def _evaluate_2a_result(
    *,
    with_agent: bool,
    session: dict[str, Any],
    snapshot_after: dict[str, Any],
    version_after: dict[str, Any],
    final_daemon: dict[str, Any],
    final_receipt: dict[str, Any] | None,
    initial_pid: Any,
    initial_epoch: Any,
    target_version: str,
    target_sha256: str,
) -> dict[str, Any]:
    damaged = (
        version_after.get("returncode") != 0
        or not snapshot_after.get("mobeExeExists")
        or not snapshot_after.get("toolPythonExists")
    )
    cli_ok = version_after.get("returncode") == 0 and version_after.get("packageVersion") == target_version
    receipt_ok = isinstance(final_receipt, dict) and final_receipt.get("version") == target_version and final_receipt.get("sha256") == target_sha256
    new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
    diff_proc = isinstance(new_pid, int) and new_pid > 0 and new_pid != initial_pid and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
    daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target_version and diff_proc
    all_ok = session.get("ok") is True and cli_ok and receipt_ok and daemon_ok
    checks = {"sessionOk": session.get("ok") is True, "cliVersionTarget": cli_ok, "receiptTarget": receipt_ok, "differentDaemonServesTarget": daemon_ok}
    if all_ok:
        return {"status": "PASS", "damaged": False, "checks": checks, "reason": f"literal 2a succeeded (withAgent={with_agent}): {ap.BASELINE_VERSION} -> {target_version}"}
    failed = [k for k, ok in checks.items() if not ok]
    return {
        "status": "FAIL",
        "damaged": damaged,
        "expectedFailureWithOpenAgent": with_agent,
        "checks": checks,
        "failedStep": "steps_2a",
        "reason": f"literal 2a failed (withAgent={with_agent}, damaged={damaged}, stepExitCodes={session.get('stepExitCodes')}): failed {', '.join(failed)}",
    }


def _wait_for_scheduled_skip_or_start(state_dir: Path) -> tuple[bool, bool, dict[str, Any]]:
    deadline = time.monotonic() + (6 * 60.0)
    events: dict[str, Any] = {}
    while time.monotonic() < deadline:
        events = ap._find_scheduler_events(state_dir)
        started = events.get("startedSchedule") is not None
        skipped = any(e.get("trigger") == "schedule" for e in (events.get("skipped") or []))
        if started:
            return False, True, events
        if skipped:
            time.sleep(10.0)
            events = ap._find_scheduler_events(state_dir)
            started = events.get("startedSchedule") is not None
            return not started, started, events
        time.sleep(POLL_INTERVAL_SECONDS)
    return False, events.get("startedSchedule") is not None, events


LITERAL_AUTO_OFF_FILE = [
    "$h = if ($env:MOBE_HOME) { $env:MOBE_HOME } else { Join-Path $HOME '.mobe' }",
    "$f = Join-Path $h 'settings.json'",
    "$s = if (Test-Path $f) { Get-Content -Raw -Encoding UTF8 $f | ConvertFrom-Json } else { [pscustomobject]@{} }",
    "$s | Add-Member -Force autoUpgrade $false",
    "[IO.File]::WriteAllText($f, ($s | ConvertTo-Json -Depth 100))",
]


def _turn_off_by_file(mobe_bin: Path, mobe_home: Path, cli_env: dict[str, str]) -> dict[str, Any]:
    path = mobe_home / "settings.json"
    before = ap._read_json_file(path) or {}
    session = _run_ps51_steps(["; ".join(LITERAL_AUTO_OFF_FILE)], env=cli_env)
    session.pop("_cimAfterStopRows", None)
    after = ap._read_json_file(path) or {}
    res, payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
    others_kept = {k: v for k, v in after.items() if k != "autoUpgrade"} == {k: v for k, v in before.items() if k != "autoUpgrade"}
    off = res.returncode == 0 and isinstance(payload, dict) and payload.get("autoUpgradeEnabled") is False
    ok = session.get("ok") is True and len(before) > 0 and others_kept and after.get("autoUpgrade") is False and off
    return {
        "ok": ok, "value": False if off else None, "returncode": 0 if ok else 1, "session": session,
        "settingsKeyCountBefore": len(before), "otherSettingsKept": others_kept, "statusShowsOff": off,
    }


def _evaluate_auto_off_result(
    *,
    set_res: dict[str, Any],
    skipped_at_schedule: bool,
    saw_started: bool,
    autoupdate_log_exists: bool,
    last_run_exists: bool,
    files_identical: bool,
    final_daemon: dict[str, Any],
    initial_pid: Any,
    initial_epoch: Any,
    final_version: dict[str, Any],
) -> dict[str, Any]:
    config_ok = set_res.get("returncode") == 0 and set_res.get("ok") is True and set_res.get("value") is False
    same_daemon = (
        final_daemon.get("running") is True
        and final_daemon.get("version") == ap.BASELINE_VERSION
        and final_daemon.get("pid") == initial_pid
        and (not initial_epoch or final_daemon.get("epoch") == initial_epoch)
    )
    no_install = not saw_started and not autoupdate_log_exists and not last_run_exists
    cli_ok = final_version.get("returncode") == 0 and final_version.get("packageVersion") == ap.BASELINE_VERSION
    checks = {
        "configSetExit0": config_ok,
        "daemonNotRestarted": same_daemon,
        "skippedAtSchedule": skipped_at_schedule,
        "noInstallAttempt": no_install,
        "filesIdentical": files_identical,
        "cliVersionWorks": cli_ok,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if not failed:
        return {"status": "PASS", "checks": checks, "reason": "autoUpgrade=false took effect without restart; 15:17 run skipped with no install attempt and files identical"}
    return {"status": "FAIL", "checks": checks, "failedStep": "auto_off", "reason": f"auto-off failed: {', '.join(failed)}"}


def _evaluate_2b_case(
    *,
    case_id: str,
    recovery: dict[str, Any],
    data_report: dict[str, Any],
    unrelated_survived: bool | None,
) -> dict[str, Any]:
    lit_ok = recovery.get("literalRecovered") is True
    corr_ok = isinstance(recovery.get("correctedFallback"), dict) and recovery["correctedFallback"].get("recovered") is True
    recovered_by = "literal_2b" if lit_ok else ("corrected_2b" if corr_ok else "none")
    data_intact = data_report.get("dataIntact")
    passed = lit_ok and data_intact is True and unrelated_survived is True
    reason = f"{case_id}: recoveredBy={recovered_by}, dataIntact={data_intact}, unrelatedPythonSurvived={unrelated_survived}"
    if data_report.get("dataIntactReason"):
        reason += f" ({data_report['dataIntactReason']})"
    return {
        "status": "PASS" if passed else "FAIL",
        "recoveredBy": recovered_by,
        "dataIntact": data_intact,
        "reason": reason,
    }


def _setup_0562_with_data(
    repo_root: Path, target: ap.TargetWheel, case_id: str, *, shift_clock: bool, step_box: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    result = wr._base_record(case_id, target)
    if target.version == ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="target_check", reason=f"target offers {target.version}, same as baseline")
        return result, None

    for name in ("UV_TOOL_DIR", "UV_TOOL_BIN_DIR"):
        os.environ.pop(name, None)
    base_env = ap._clean_base_env()
    step_box["step"] = "install_baseline"
    ok_base, mobe_bin, tool_dir, result["baselineInstall"] = wr._run_tag_installer(repo_root, base_env, track="stable", uninstall_first=True)
    if not ok_base or mobe_bin is None or tool_dir is None:
        result.update(status="VOID", failedStep="install_baseline", reason="failed to install 0.5.6.2")
        return result, None

    mobe_home = ap._make_fresh_mobe_home(case_id)
    cli_env, tool_dir = wr._build_cli_env(base_env, mobe_home)

    step_box["step"] = "initial_version"
    v_res, v_before = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
    result["initialVersion"] = ap._project_version(v_before, v_res)
    if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="initial_version", reason="installed version is not 0.5.6.2")
        return result, None

    step_box["step"] = "set_track"
    t_res, t_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "updateTrack", "internal", "--json"], env=cli_env)
    result["setTrack"] = ap._project_config_set(t_payload, t_res)
    if t_res.returncode != 0 or not isinstance(t_payload, dict) or t_payload.get("value") != "internal":
        result.update(status="FAIL", failedStep="set_track", reason="mobe config set updateTrack internal failed")
        return result, None

    clock_state = ap.ClockShiftState()
    daemon_env = dict(cli_env)
    expected_local_date: str | None = None
    if shift_clock:
        step_box["step"] = "clock_shift"
        tool_py = wr._tool_python_path(tool_dir)
        py_bin = tool_py if tool_py.is_file() else Path(sys.executable)
        tz_value = ap._compute_posix_tz_for_target(datetime.now(ap.UTC))
        tz_moved, tz_probe = ap._prove_tz_works(py_bin, cli_env, tz_value)
        if tz_moved:
            result["clock"] = {"method": "tz_env", "tzProbe": tz_probe}
            daemon_env["TZ"] = tz_value
            if isinstance(tz_probe.get("targetLocal"), str):
                expected_local_date = tz_probe["targetLocal"].split("T", 1)[0]
        else:
            clock_ok, clock_state, shift_details = ap._set_system_clock_to_1515(py_bin, cli_env)
            result["clock"] = {"method": "system_clock", "tzProbe": tz_probe, "systemClockShift": shift_details}
            if not clock_ok:
                result.update(status="BLOCKED", failedStep="clock_shift", reason="could not shift clock before 15:17")
                return result, None
            if isinstance(shift_details.get("afterLocal"), str):
                expected_local_date = shift_details["afterLocal"].split("T", 1)[0]

    result["toolDirTail"] = "/".join(tool_dir.parts[-2:])
    ctx = {
        "base_env": base_env, "cli_env": cli_env, "daemon_env": daemon_env,
        "mobe_bin": mobe_bin, "tool_dir": tool_dir, "mobe_home": mobe_home,
        "state_dir": mobe_home / "state", "clock_state": clock_state,
        "expected_local_date": expected_local_date,
    }
    return result, ctx


def _run_case(case_id: str, repo_root: Path, target: ap.TargetWheel, out_dir: Path, step_box: dict[str, str]) -> dict[str, Any]:
    shift_clock = case_id in ("scheduled-damage", "auto-off")
    result, ctx = _setup_0562_with_data(repo_root, target, case_id, shift_clock=shift_clock, step_box=step_box)
    if ctx is None:
        return result

    base_env, cli_env, daemon_env = ctx["base_env"], ctx["cli_env"], ctx["daemon_env"]
    mobe_bin, tool_dir, mobe_home, state_dir = ctx["mobe_bin"], ctx["tool_dir"], ctx["mobe_home"], ctx["state_dir"]
    clock_state = ctx["clock_state"]

    init_attempted = False
    initial_pid: Any = None
    extra_proc: subprocess.Popen[str] | None = None
    unrelated_proc: subprocess.Popen[str] | None = None
    try:
        step_box["step"] = "init"
        init_attempted = True
        i_res, i_payload = wr._safe_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=daemon_env, timeout=180.0)
        result["initResult"] = ap._project_init(i_payload, i_res)
        if i_res.returncode != 0 or not isinstance(i_payload, dict):
            result.update(status="FAIL", failedStep="init", exitCode=i_res.returncode, reason="mobe init failed")
            return result

        step_box["step"] = "seed_settings"
        f_res, f_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "forwarding.mode", "off", "--json"], env=cli_env)
        result["seedForwardingMode"] = ap._project_config_set(f_payload, f_res)
        wr._safe_mobe_json(mobe_bin, ["config", "set", "dispatch.reminder", wr.RECOVERY_SETTING_VALUE, "--json"], env=cli_env)

        step_box["step"] = "initial_daemon_status"
        st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = ap._extract_daemon_info(st_payload)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True:
            result.update(status="FAIL", failedStep="initial_daemon_status", exitCode=st_res.returncode, reason="initial daemon not serving")
            return result
        initial_pid, initial_epoch = initial_daemon.get("pid"), initial_daemon.get("epoch")

        if shift_clock:
            step_box["step"] = "upgrade_status_before"
            up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            for _ in range(2):
                sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
                if isinstance(sched, dict) and sched.get("nextRunAt"):
                    break
                time.sleep(1.0)
                up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            result["upgradeStatusBefore"] = ap._project_upgrade_status(up_before, up_res)
            next_ok, next_detail = ap._check_next_run_at(result["upgradeStatusBefore"], ctx["expected_local_date"])
            if not next_ok:
                result.update(status="VOID", failedStep="upgrade_status_before", reason=next_detail)
                return result

        settings_before = wr._file_digest(mobe_home / "settings.json")
        home_data_before = wr._snapshot_home_data(mobe_home)
        sqlite_before = _count_sqlite_files(mobe_home)

        need_extra = case_id in ("scheduled-damage", "steps-safe-with-agent", "steps-recover")
        need_unrelated = case_id in ("scheduled-damage", "steps-recover")
        if need_extra:
            extra_proc = _spawn_sleeper(wr._tool_python_path(tool_dir), base_env)
            time.sleep(0.5)
        if need_unrelated:
            unrelated_proc = _spawn_sleeper(Path(sys.executable), base_env)
            time.sleep(0.25)

        step_box["step"] = "snapshot_before"
        snap_before = wr._take_snapshot(mobe_bin, tool_dir, initial_pid)
        files_before = wr._inventory_tool_folder(tool_dir / "mobe")
        procs_before = wr._list_tool_processes(tool_dir / "mobe", base_env)
        (out_dir / "tool-files-before.json").write_text(json.dumps(files_before, sort_keys=True) + "\n", encoding="utf-8")
        result.update(snapshotBefore=snap_before, toolProcessesBefore=procs_before)

        if case_id == "auto-off":
            step_box["step"] = "disable_auto_upgrade"
            dset_res, dset_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "autoUpgrade", "false", "--json"], env=cli_env)
            set_proj = {**ap._project_config_set(dset_payload, dset_res), "returncode": dset_res.returncode}
            result["commandAccepted"] = set_proj.get("ok") is True and dset_res.returncode == 0
            if not result["commandAccepted"]:
                result["disableByCommand"] = set_proj
                set_proj = _turn_off_by_file(mobe_bin, mobe_home, cli_env)
            up_after_res, up_after = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            result.update(disableAutoUpgrade=set_proj, upgradeStatusAfterDisable=ap._project_upgrade_status(up_after, up_after_res))

            step_box["step"] = "wait_past_1517"
            skipped_ok, saw_started, evs = _wait_for_scheduled_skip_or_start(state_dir)
            files_after = wr._inventory_tool_folder(tool_dir / "mobe")
            d_res, d_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
            final_daemon = ap._extract_daemon_info(d_payload) if d_res.returncode == 0 else {"running": False}
            fv_res, fv_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            final_version = {**ap._project_version(fv_payload, fv_res), "returncode": fv_res.returncode}
            au_log_exists = (state_dir / "autoupdate.log").is_file()
            last_run_exists = (state_dir / "autoupdate-last.json").is_file()
            result.update(
                schedulerEvents=evs,
                autoupdateLogExists=au_log_exists,
                autoupdateLastExists=last_run_exists,
                filesIdentical=(files_after == files_before),
                finalDaemon=final_daemon,
                finalVersion=final_version,
            )
            result.update(_evaluate_auto_off_result(
                set_res=set_proj, skipped_at_schedule=skipped_ok, saw_started=saw_started,
                autoupdate_log_exists=au_log_exists, last_run_exists=last_run_exists,
                files_identical=(files_after == files_before), final_daemon=final_daemon,
                initial_pid=initial_pid, initial_epoch=initial_epoch, final_version=final_version,
            ))
            wr._recheck_target(result, target)
            return result

        if case_id in ("steps-safe-clean", "steps-safe-with-agent"):
            step_box["step"] = "steps_2a"
            cmds_2a = [
                "mobe daemon stop",
                "$env:MOBE_TRACK='internal'; irm https://dl.hyprial.com/install.ps1 | iex",
                "mobe daemon start",
            ]
            session = _run_ps51_steps(cmds_2a, env=cli_env)
            snap_after = wr._take_snapshot(mobe_bin, tool_dir, initial_pid)
            files_after = wr._inventory_tool_folder(tool_dir / "mobe")
            procs_after = wr._list_tool_processes(tool_dir / "mobe", base_env)
            diff = wr._diff_tool_inventory(files_before, files_after, mobe_exe_before=snap_before["mobeExeExists"], mobe_exe_after=snap_after["mobeExeExists"])
            (out_dir / "tool-files-after.json").write_text(json.dumps(files_after, sort_keys=True) + "\n", encoding="utf-8")
            (out_dir / "tool-files-diff.json").write_text(json.dumps(diff, sort_keys=True) + "\n", encoding="utf-8")
            va_res = wr._safe_run_cmd([str(mobe_bin), "version", "--json"], env=cli_env, timeout=30.0)
            va_payload = ap._parse_last_json_object(va_res.stdout)
            ver_after = {"returncode": va_res.returncode, "timedOut": va_res.timed_out, "packageVersion": va_payload.get("packageVersion") if isinstance(va_payload, dict) else None}
            if (le := wr._last_stderr_line(va_res.stderr)) is not None:
                ver_after["lastStderrLine"] = le
            d_res, d_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
            final_daemon = ap._extract_daemon_info(d_payload) if d_res.returncode == 0 else {"running": False}
            final_receipt = ap._project_receipt(ap._read_json_file(ap._receipt_path(cli_env)))
            result.update(
                session2a=session, snapshotAfter=snap_after, toolProcessesAfter=procs_after,
                toolFileDiffSummary={k: diff[k] for k in ("beforeCount", "afterCount", "missingCount", "addedCount", "sizeChangedCount", "firstMissingOrChanged")},
                versionAfter=ver_after, finalDaemon=final_daemon, finalReceipt=final_receipt,
            )
            result.update(_evaluate_2a_result(
                with_agent=(case_id == "steps-safe-with-agent"), session=session, snapshot_after=snap_after,
                version_after=ver_after, final_daemon=final_daemon, final_receipt=final_receipt,
                initial_pid=initial_pid, initial_epoch=initial_epoch, target_version=target.version, target_sha256=target.sha256,
            ))
            wr._recheck_target(result, target)
            return result

        if case_id == "scheduled-damage":
            step_box["step"] = "wait_scheduled_failure"
            sched_done, sched_last = _wait_for_scheduled_failure(state_dir)
            result["scheduledRun"] = {"done": sched_done, "lastRun": sched_last}
        else:
            step_box["step"] = "break_via_manual_upgrade"
            u_res, u_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=wr.UPGRADE_TIMEOUT_SECONDS)
            result["manualUpgrade"] = mp._project_manual_upgrade(u_payload, u_res)

        step_box["step"] = "snapshot_after_failure"
        snap_after = wr._take_snapshot(mobe_bin, tool_dir, initial_pid)
        files_after = wr._inventory_tool_folder(tool_dir / "mobe")
        procs_after = wr._list_tool_processes(tool_dir / "mobe", base_env)
        diff = wr._diff_tool_inventory(files_before, files_after, mobe_exe_before=snap_before["mobeExeExists"], mobe_exe_after=snap_after["mobeExeExists"])
        (out_dir / "tool-files-after.json").write_text(json.dumps(files_after, sort_keys=True) + "\n", encoding="utf-8")
        (out_dir / "tool-files-diff.json").write_text(json.dumps(diff, sort_keys=True) + "\n", encoding="utf-8")
        va_res = wr._safe_run_cmd([str(mobe_bin), "version", "--json"], env=cli_env, timeout=30.0)
        va_payload = ap._parse_last_json_object(va_res.stdout)
        ver_after = {"returncode": va_res.returncode, "timedOut": va_res.timed_out, "packageVersion": va_payload.get("packageVersion") if isinstance(va_payload, dict) else None}
        if (le := wr._last_stderr_line(va_res.stderr)) is not None:
            ver_after["lastStderrLine"] = le
        result.update(
            snapshotAfterFailure=snap_after,
            toolProcessesAfterFailure=procs_after,
            toolFileDiffSummary={k: diff[k] for k in ("beforeCount", "afterCount", "missingCount", "addedCount", "sizeChangedCount", "firstMissingOrChanged")},
            versionAfterFailure=ver_after,
            damaged=(ver_after["returncode"] != 0 or not snap_after["mobeExeExists"] or not snap_after["toolPythonExists"]),
        )

        step_box["step"] = "steps_2b_recovery"
        rec_report = _run_2b_recovery_sequence(
            mobe_bin=mobe_bin, tool_dir=tool_dir, cli_env=cli_env, base_env=base_env,
            target=target, unrelated_pid=unrelated_proc.pid if unrelated_proc else None,
        )
        result["recovery2b"] = rec_report

        step_box["step"] = "data_integrity_check"
        wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
        data_report = _evaluate_strict_data_integrity(
            mobe_home=mobe_home, before_digests=home_data_before, settings_before=settings_before, sqlite_before_count=sqlite_before
        )
        result["dataIntegrity"] = data_report
        result.update(_evaluate_2b_case(
            case_id=case_id, recovery=rec_report, data_report=data_report,
            unrelated_survived=rec_report.get("unrelatedPythonSurvived"),
        ))
        wr._recheck_target(result, target)
        return result
    finally:
        _terminate_proc(extra_proc, base_env)
        _terminate_proc(unrelated_proc, base_env)
        if init_attempted:
            wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
            if wr._is_pid_alive(initial_pid):
                wr._kill_pid(initial_pid, base_env)
            if result["status"] != "PASS":
                result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)
        ap._restore_system_clock(clock_state, base_env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Windows user steps (2a/2b), auto-off, and scheduled-failure damage.")
    parser.add_argument("--case", required=True, choices=("auto-off", "steps-recover", "scheduled-damage", "steps-safe-clean", "steps-safe-with-agent"), help="Case to run.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    args = parser.parse_args(argv)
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

    try:
        outcome = _run_case(args.case, repo_root, target, out_dir, step_box)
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
