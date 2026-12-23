#!/usr/bin/env python3
# Probe: real manual update (`mobe daemon upgrade --json`) from public 0.5.6.2
# on Windows.
# - Reuses helpers from scripts/verify/autoupdate_probe.py without modifying it.
# - Installs 0.5.6.2 from https://dl.hyprial.com using the v0.5.6.2 tag
#   installer, configures `updateTrack internal`, starts the daemon without
#   shifting the clock (VOID if nextRunAt is less than 15 minutes away), runs
#   `mobe daemon upgrade --json` once (10-minute cap, no --force, no retry, no
#   other mobe process while it runs), then polls `mobe version --json` and
#   `mobe daemon status --json` every 10s for up to 2 minutes.
# - Public output discipline: never prints environment variables, raw stdout or
#   stderr, local paths, or raw/redacted log files; records named fields only
#   and allow-listed failure diagnostics when non-PASS.
"""End-to-end probe verifying manual `mobe daemon upgrade` from 0.5.6.2 on Windows."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import platform
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap

MANUAL_UPGRADE_TIMEOUT_SECONDS = 10 * 60.0
POST_WAIT_TIMEOUT_SECONDS = 2 * 60.0
POST_POLL_INTERVAL_SECONDS = 10.0
MIN_NEXT_RUN_LEAD_SECONDS = 15 * 60.0
CASE_ID = "windows-manual"


def _check_next_run_far_enough(
    upgrade_status: dict[str, Any] | None, *, now_local: datetime | None = None
) -> tuple[bool, str]:
    scheduler = upgrade_status.get("scheduler") if isinstance(upgrade_status, dict) else None
    next_run = scheduler.get("nextRunAt") if isinstance(scheduler, dict) else None
    if not isinstance(next_run, str) or not next_run:
        return False, "scheduler.nextRunAt missing; cannot confirm scheduled run is >= 15m away"
    try:
        parsed = datetime.fromisoformat(next_run)
    except ValueError:
        return False, f"scheduler.nextRunAt unparseable: {next_run}"
    current = datetime.now(parsed.tzinfo) if now_local is None else now_local
    if parsed.tzinfo is None and current.tzinfo is not None:
        current = current.replace(tzinfo=None)
    elif parsed.tzinfo is not None and current.tzinfo is None:
        current = current.replace(tzinfo=parsed.tzinfo)
    lead_seconds = (parsed - current).total_seconds()
    if lead_seconds < MIN_NEXT_RUN_LEAD_SECONDS:
        return False, f"scheduler.nextRunAt {next_run} is only {int(lead_seconds)}s away (< 15m)"
    return True, next_run


def _has_any_scheduled_start(state_dir: Path) -> bool:
    logs_dir = state_dir / "logs"
    if not logs_dir.is_dir():
        return False
    for path in sorted(p for p in logs_dir.rglob("daemon.jsonl*") if p.is_file()):
        for entry in ap._iter_jsonl_dicts(path):
            if entry.get("event") == "autoupdate.run.started":
                return True
    return False


def _project_manual_upgrade(payload: dict[str, Any] | None, res: ap.CmdResult) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    out = ap._pick_scalars(
        payload,
        ("ok", "upgraded", "code", "track", "resolvedVersion", "resolvedSha256", "restartRequired", "skipped", "declinedDowngrade"),
    )
    out.update(returncode=res.returncode, timedOut=res.timed_out)
    if (err := ap._sanitize_free_text(payload.get("error"))) is not None:
        out["error"] = err
    if isinstance(payload.get("restart"), dict):
        r = ap._pick_scalars(payload["restart"], ("restarted", "confirmed", "awaitingConfirmation"))
        if isinstance(payload["restart"].get("after"), dict):
            r["after"] = ap._pick_scalars(payload["restart"]["after"], ("running", "pid", "epoch", "version"))
        out["restart"] = r
    return out


def _evaluate_manual_result(
    *,
    upgrade_cmd: dict[str, Any],
    receipt: dict[str, Any] | None,
    final_version: dict[str, Any] | None,
    final_daemon: dict[str, Any],
    initial_pid: Any,
    initial_epoch: Any,
    target_version: str,
    target_sha256: str,
    saw_scheduled_start: bool,
) -> dict[str, Any]:
    command_ok = (
        upgrade_cmd.get("returncode") == 0
        and upgrade_cmd.get("ok") is True
        and upgrade_cmd.get("upgraded") is True
    )
    receipt_ok = (
        isinstance(receipt, dict)
        and receipt.get("version") == target_version
        and receipt.get("sha256") == target_sha256
    )
    cli_ok = (
        isinstance(final_version, dict)
        and final_version.get("packageVersion") == target_version
    )
    new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
    different_process = (
        isinstance(new_pid, int)
        and new_pid > 0
        and new_pid != initial_pid
        and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
    )
    daemon_ok = (
        final_daemon.get("running") is True
        and final_daemon.get("version") == target_version
        and different_process
    )
    no_scheduled_ok = not saw_scheduled_start

    checks = {
        "commandSucceeded": command_ok,
        "receiptMatchesTarget": receipt_ok,
        "cliVersionMatchesTarget": cli_ok,
        "differentDaemonServesTarget": daemon_ok,
        "noScheduledAutoupdate": no_scheduled_ok,
    }
    failed_checks = [name for name, passed in checks.items() if not passed]
    if not failed_checks:
        return {
            "status": "PASS",
            "checks": checks,
            "failedChecks": [],
            "reason": f"manual upgrade moved {ap.BASELINE_VERSION} -> {target_version} and restarted daemon pid {initial_pid} -> {new_pid}",
        }

    installed_new = receipt_ok or cli_ok
    if installed_new and not daemon_ok:
        if final_daemon.get("running") is not True:
            detail = f"new version {target_version} installed, but daemon is not running"
        else:
            detail = (
                f"new version {target_version} installed, but daemon is still old "
                f"(version={final_daemon.get('version')}, pid={new_pid})"
            )
        reason = f"{detail}; failed checks: {', '.join(failed_checks)}"
    else:
        reason = f"manual upgrade failed; failed checks: {', '.join(failed_checks)}"

    verdict: dict[str, Any] = {
        "status": "FAIL",
        "checks": checks,
        "failedChecks": failed_checks,
        "failedStep": "manual_upgrade" if not command_ok else "verify_after_upgrade",
        "exitCode": upgrade_cmd.get("returncode"),
        "reason": reason,
    }
    if isinstance(upgrade_cmd.get("code"), str) and upgrade_cmd["code"]:
        verdict["errorCode"] = upgrade_cmd["code"]
    return verdict


def _poll_after_upgrade(
    *,
    mobe_bin: Path,
    cli_env: dict[str, str],
    state_dir: Path,
    target: ap.TargetWheel,
    upgrade_cmd: dict[str, Any],
    initial_pid: Any,
    initial_epoch: Any,
    result: dict[str, Any],
) -> dict[str, Any]:
    receipt_file = ap._receipt_path(cli_env)
    started_mono = time.monotonic()
    deadline = started_mono + POST_WAIT_TIMEOUT_SECONDS

    final_version: dict[str, Any] | None = None
    final_daemon: dict[str, Any] = {}
    final_receipt: dict[str, Any] | None = None
    saw_scheduled = False
    verdict: dict[str, Any] = {}

    while True:
        v_res, v_payload = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        if v_res.returncode == 0 and isinstance(v_payload, dict):
            final_version = ap._project_version(v_payload, v_res)
        d_res, d_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        if d_res.returncode == 0 and isinstance(d_payload, dict):
            final_daemon = ap._extract_daemon_info(d_payload)
        elif d_res.returncode != 0:
            final_daemon = {"running": False}
        final_receipt = ap._project_receipt(ap._read_json_file(receipt_file))
        saw_scheduled = _has_any_scheduled_start(state_dir)

        verdict = _evaluate_manual_result(
            upgrade_cmd=upgrade_cmd,
            receipt=final_receipt,
            final_version=final_version,
            final_daemon=final_daemon,
            initial_pid=initial_pid,
            initial_epoch=initial_epoch,
            target_version=target.version,
            target_sha256=target.sha256,
            saw_scheduled_start=saw_scheduled,
        )
        if verdict["status"] == "PASS" or saw_scheduled:
            break
        installed_or_cmd_ok = (
            verdict["checks"]["commandSucceeded"]
            or verdict["checks"]["receiptMatchesTarget"]
            or verdict["checks"]["cliVersionMatchesTarget"]
        )
        if not installed_or_cmd_ok or time.monotonic() >= deadline:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(POST_POLL_INTERVAL_SECONDS, remaining))

    result["times"]["postPollElapsedSec"] = round(time.monotonic() - started_mono, 2)
    result.update(
        finalVersion=final_version,
        finalReceipt=final_receipt,
        finalDaemon=final_daemon,
        sawScheduledAutoupdate=saw_scheduled,
    )
    return verdict


def _run_manual_case(
    *, repo_root: Path, target: ap.TargetWheel, candidate_mode: bool, step_box: dict[str, str]
) -> dict[str, Any]:
    step_box["step"] = "setup"
    result: dict[str, Any] = {
        "case": CASE_ID,
        "platform": sys.platform,
        "arch": platform.machine(),
        "status": "FAIL",
        "reason": "",
        "target": {
            "track": target.track,
            "source": "loopback" if candidate_mode else "public",
            "version": target.version,
            "wheel": target.name,
            "sha256": target.sha256,
        },
        "times": {"caseStartedAt": ap._utc_now_iso()},
        "checks": dict.fromkeys(
            ("commandSucceeded", "receiptMatchesTarget", "cliVersionMatchesTarget", "differentDaemonServesTarget", "noScheduledAutoupdate"),
            False,
        ),
    }

    def _stop(status: str, reason: str, *, step: str, exit_code: int | None = None, error_code: Any = None) -> dict[str, Any]:
        result.update(status=status, reason=reason, failedStep=step)
        if exit_code is not None:
            result["exitCode"] = exit_code
        if isinstance(error_code, str) and error_code:
            result["errorCode"] = error_code
        return result

    if target.version == ap.BASELINE_VERSION and not candidate_mode:
        return _stop("VOID", f"target track {target.track!r} offers {target.version}, same as baseline {ap.BASELINE_VERSION}", step="target_check")

    base_env = ap._clean_base_env()
    step_box["step"] = "install_baseline"
    install_ok, mobe_bin, _, result["baselineInstall"] = ap._install_baseline_0562(repo_root, base_env)
    if not install_ok or mobe_bin is None:
        return _stop(
            "VOID",
            "failed to install 0.5.6.2 with v0.5.6.2 installer",
            step="install_baseline",
            exit_code=result["baselineInstall"].get("returncode"),
            error_code=result["baselineInstall"].get("code"),
        )

    uv_path, tool_bin_dir, _ = ap._resolve_uv_paths(base_env)
    mobe_home = ap._make_fresh_mobe_home("manual")
    state_dir = mobe_home / "state"
    cli_env = ap._prepend_path(base_env, [tool_bin_dir, uv_path.parent])
    cli_env.update({
        "MOBE_HOME": str(mobe_home),
        "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_USAGE_DISABLE": "1",
        "MOBE_OWNER": "probe",
        "MOBE_SERVICE_AUTOINSTALL": "0",
    })
    cli_env.pop("HARNESS_STATE_DIR", None)
    cli_env.pop("HARNESS_SOCKET_PATH", None)

    step_box["step"] = "initial_version"
    v_res, version_before = ap._run_mobe_json(mobe_bin, ["version", "--json"], env={**cli_env, "MOBE_DL_BASE": ap.DEFAULT_INSTALL_BASE})
    result["initialVersion"] = ap._project_version(version_before, v_res)
    if v_res.returncode != 0 or not isinstance(version_before, dict) or version_before.get("packageVersion") != ap.BASELINE_VERSION:
        got = version_before.get("packageVersion") if isinstance(version_before, dict) else "unknown"
        return _stop("VOID", f"installed version is not {ap.BASELINE_VERSION}: {got}", step="initial_version", exit_code=v_res.returncode, error_code=result["initialVersion"].get("code"))

    cli_env["MOBE_DL_BASE"] = target.dl_base if candidate_mode else ap.DEFAULT_INSTALL_BASE
    if target.track != "stable":
        step_box["step"] = "set_track"
        t_res, track_set = ap._run_mobe_json(mobe_bin, ["config", "set", "updateTrack", target.track, "--json"], env=cli_env)
        result["setTrack"] = ap._project_config_set(track_set, t_res)
        if t_res.returncode != 0 or not isinstance(track_set, dict) or track_set.get("value") != target.track:
            return _stop("FAIL", f"mobe config set updateTrack {target.track} failed", step="set_track", exit_code=t_res.returncode, error_code=result["setTrack"].get("code"))

    init_attempted = False
    try:
        step_box["step"] = "init"
        init_attempted = True
        init_res, init_payload = ap._run_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=cli_env, timeout=180.0)
        result["initResult"] = ap._project_init(init_payload, init_res)
        if init_res.returncode != 0 or not isinstance(init_payload, dict):
            return _stop("FAIL", "mobe init --no-service --json failed", step="init", exit_code=init_res.returncode, error_code=result["initResult"].get("code"))
        result["times"]["daemonStartedAt"] = ap._utc_now_iso()

        step_box["step"] = "initial_daemon_status"
        st_res, status_before = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = ap._extract_daemon_info(status_before)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True:
            return _stop("FAIL", "initial daemon is not serving", step="initial_daemon_status", exit_code=st_res.returncode)

        step_box["step"] = "upgrade_status_before"
        up_res, up_before = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        for _ in range(2):
            sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
            if isinstance(sched, dict) and sched.get("nextRunAt"):
                break
            time.sleep(1.0)
            up_res, up_before = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        result["upgradeStatusBefore"] = ap._project_upgrade_status(up_before, up_res)
        far_ok, far_detail = _check_next_run_far_enough(result["upgradeStatusBefore"])
        if not far_ok:
            return _stop("VOID", far_detail, step="upgrade_status_before", exit_code=up_res.returncode)

        step_box["step"] = "manual_upgrade"
        upgrade_started_mono = time.monotonic()
        result["times"]["manualUpgradeStartedAt"] = ap._utc_now_iso()
        u_res, u_payload = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=MANUAL_UPGRADE_TIMEOUT_SECONDS)
        result["times"]["manualUpgradeElapsedSec"] = round(time.monotonic() - upgrade_started_mono, 2)
        upgrade_cmd = _project_manual_upgrade(u_payload, u_res)
        result["manualUpgrade"] = upgrade_cmd

        step_box["step"] = "verify_after_upgrade"
        verdict = _poll_after_upgrade(
            mobe_bin=mobe_bin,
            cli_env=cli_env,
            state_dir=state_dir,
            target=target,
            upgrade_cmd=upgrade_cmd,
            initial_pid=initial_daemon.get("pid"),
            initial_epoch=initial_daemon.get("epoch"),
            result=result,
        )
        result.update(verdict)

        step_box["step"] = "target_recheck"
        try:
            end_target = ap._fetch_target_wheel(target.dl_base, target.track)
        except Exception as error:
            result["targetAfterError"] = type(error).__name__
        else:
            result["targetAfter"] = {"version": end_target.version, "wheel": end_target.name, "sha256": end_target.sha256}
            if result["status"] != "PASS" and (end_target.version, end_target.sha256) != (target.version, target.sha256):
                return _stop("VOID", f"target changed during run: {target.version} -> {end_target.version}", step="target_recheck")
        return result
    finally:
        if init_attempted:
            ap._run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
        if result["status"] != "PASS" and init_attempted:
            result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe real manual `mobe daemon upgrade` from public 0.5.6.2 on Windows.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    parser.add_argument("--candidate-dl-base", default=ap.CANDIDATE_DL_BASE or None, help="Optional loopback http:// MOBE_DL_BASE serving a candidate stable wheel.")
    parser.add_argument("--candidate-wheel-dir", type=Path, default=Path(ap.CANDIDATE_WHEEL_DIR) if ap.CANDIDATE_WHEEL_DIR else None, help="Optional directory containing a candidate stable wheel to serve on loopback.")
    return parser.parse_args(argv)


def _execute_with_target(*, repo_root: Path, target_dl_base: str, target_track: str, candidate_mode: bool, results_path: Path) -> dict[str, Any]:
    step_box = {"step": "fetch_target"}
    try:
        target = ap._fetch_target_wheel(target_dl_base, target_track)
    except Exception as error:
        outcome = {
            "case": CASE_ID, "platform": sys.platform, "arch": platform.machine(), "status": "VOID",
            "failedStep": "fetch_target", "errorType": type(error).__name__,
            "reason": f"failed to read target SHA256SUMS ({type(error).__name__})",
            "times": {"caseStartedAt": ap._utc_now_iso()},
        }
        ap._append_result(results_path, outcome)
        return outcome

    try:
        outcome = _run_manual_case(repo_root=repo_root, target=target, candidate_mode=candidate_mode, step_box=step_box)
    except Exception as error:
        outcome = {
            "case": CASE_ID, "platform": sys.platform, "arch": platform.machine(), "status": "FAIL",
            "failedStep": step_box["step"], "errorType": type(error).__name__,
            "reason": f"unexpected {type(error).__name__} at step {step_box['step']}",
            "times": {"caseStartedAt": ap._utc_now_iso()},
        }
    ap._append_result(results_path, outcome)
    return outcome


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")

    if args.candidate_dl_base and args.candidate_wheel_dir:
        raise ValueError("pass at most one of --candidate-dl-base or --candidate-wheel-dir")

    if args.candidate_dl_base:
        outcome = _execute_with_target(repo_root=repo_root, target_dl_base=ap._validate_loopback_base(args.candidate_dl_base), target_track="stable", candidate_mode=True, results_path=results_path)
    elif args.candidate_wheel_dir is not None:
        with ap._LoopbackWheelServer(args.candidate_wheel_dir.resolve()) as server:
            outcome = _execute_with_target(repo_root=repo_root, target_dl_base=server.base_url, target_track="stable", candidate_mode=True, results_path=results_path)
    else:
        outcome = _execute_with_target(repo_root=repo_root, target_dl_base=ap.DEFAULT_INSTALL_BASE, target_track=ap.DEFAULT_TARGET_TRACK, candidate_mode=False, results_path=results_path)

    ap._write_summary([outcome])
    return 0 if outcome.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
