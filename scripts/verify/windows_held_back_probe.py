#!/usr/bin/env python3
# Probe: can the server keep an old Windows 0.5.6.2 client from updating by
# holding back, removing, or downgrading the win_amd64 line in SHA256SUMS?
# - Installs public 0.5.6.2 via the v0.5.6.2 tag installer (PSMODULEPATH
#   removed), sets `updateTrack internal`, and serves a local 127.0.0.1 HTTP
#   mirror of `wheel/internal/SHA256SUMS` with NO wheel files (so any download
#   attempt shows up in the request log).
# - Three server states on the same 0.5.6.2 install and running daemon:
#   1. `win_amd64 = 0.5.6.2` (copied from public wheel/stable/SHA256SUMS; other
#      4 lines stay on the newer public internal build): runs manual
#      `mobe daemon upgrade --json` AND scheduled 15:17 run.
#   2. `win_amd64` line removed: runs manual `mobe daemon upgrade --json`
#      (expects UPGRADE_CHECK_FAILED) and verifies files, daemon and CLI stay
#      unchanged.
#   3. `win_amd64 = 0.5.5.7`: runs manual `mobe daemon upgrade --json` AND a
#      scheduled run (expects ok: true, declinedDowngrade: true, zero wheel
#      downloads, zero file changes).
# - Public output discipline: named fields only, no env printed, no raw
#   stdout/stderr, no local paths, no raw/redacted log files.
"""Windows held-back SHA256SUMS server-control probe for 0.5.6.2 clients."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import platform
import re
import sys
import threading
import time
from typing import Any
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap
import manual_update_probe as mp
import windows_update_recovery_probe as wr

SCHEDULE_WAIT_SECONDS = 8 * 60.0
POLL_INTERVAL_SECONDS = 3.0
WIN_LINE_RE = re.compile(r"^[0-9a-fA-F]{64}\s+\*?mobe-[^\s]+-win_amd64\.whl\s*$")
SYNTHETIC_0557_LINE = "0" * 64 + "  mobe-0.5.5.7-cp312-abi3-win_amd64.whl"


class _HeldBackServer:
    """Loopback HTTP server serving only /wheel/internal/SHA256SUMS and logging every path."""

    def __init__(self, initial_manifest: str) -> None:
        self._lock = threading.Lock()
        self._manifest = initial_manifest
        self._requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def set_manifest(self, text: str) -> None:
        with self._lock:
            self._manifest = text

    def clear_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            snap = list(self._requests)
            self._requests.clear()
            return snap

    def snapshot_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._requests)

    def __enter__(self) -> _HeldBackServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/wheel/internal/SHA256SUMS":
                    with parent._lock:
                        body = parent._manifest.encode("utf-8")
                        parent._requests.append({"method": "GET", "path": path, "status": 200})
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                with parent._lock:
                    parent._requests.append({"method": "GET", "path": path, "status": 404})
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


def _fetch_manifest_text(track: str) -> str:
    url = f"{ap.DEFAULT_INSTALL_BASE}/wheel/{track}/SHA256SUMS"
    req = urllib.request.Request(url, headers={"User-Agent": "mobe-autoupdate-probe"})
    with urllib.request.urlopen(req, timeout=ap.MANIFEST_TIMEOUT_SECONDS) as resp:
        return resp.read().decode("utf-8")


def _extract_win_line(manifest: str) -> str | None:
    for raw in manifest.splitlines():
        line = raw.strip()
        if WIN_LINE_RE.fullmatch(line):
            return line
    return None


def _build_held_back_manifests(internal_text: str, stable_text: str) -> tuple[str, str, str, str]:
    stable_win = _extract_win_line(stable_text)
    if stable_win is None or "mobe-0.5.6.2-" not in stable_win:
        raise RuntimeError("public stable SHA256SUMS does not contain a 0.5.6.2 win_amd64 line")
    other_lines = [raw.strip() for raw in internal_text.splitlines() if raw.strip() and not WIN_LINE_RE.fullmatch(raw.strip())]
    if len(other_lines) < 1:
        raise RuntimeError("public internal SHA256SUMS missing non-Windows lines")
    state1 = "\n".join([*other_lines, stable_win]) + "\n"
    state2 = "\n".join(other_lines) + "\n"
    state3 = "\n".join([*other_lines, SYNTHETIC_0557_LINE]) + "\n"
    return state1, state2, state3, "synthetic_0557_manifest_line"


def _only_manifest_requests(requests: list[dict[str, Any]], *, min_count: int) -> bool:
    return len(requests) >= min_count and all(row.get("path") == "/wheel/internal/SHA256SUMS" for row in requests)


def _project_upgrade_answer(payload: dict[str, Any] | None, res: ap.CmdResult) -> dict[str, Any]:
    out = mp._project_manual_upgrade(payload, res)
    if isinstance(payload, dict) and (reason := ap._sanitize_free_text(payload.get("reason"))) is not None:
        out["reason"] = reason
    return out


def _wait_for_scheduled_completion(state_dir: Path, *, min_completed_count: int, prev_last_at: Any) -> tuple[bool, dict[str, Any] | None, dict[str, Any]]:
    deadline = time.monotonic() + SCHEDULE_WAIT_SECONDS
    last_file = state_dir / "autoupdate-last.json"
    last_run: dict[str, Any] | None = None
    events: dict[str, Any] = {}
    while time.monotonic() < deadline:
        events = ap._find_scheduler_events(state_dir)
        last_run = ap._project_last_run(ap._read_json_file(last_file))
        started_ok = events.get("startedSchedule") is not None
        completed_enough = len(events.get("completed") or []) >= min_completed_count
        last_updated = isinstance(last_run, dict) and last_run.get("at") != prev_last_at
        if started_ok and completed_enough and last_updated:
            return True, last_run, events
        if events.get("skipped") or events.get("failed"):
            return False, last_run, events
        time.sleep(POLL_INTERVAL_SECONDS)
    return False, last_run, events


def _shift_clock_before(target_dt: datetime, python_bin: Path, env: dict[str, str]) -> tuple[bool, dict[str, Any]]:
    target_local = target_dt - timedelta(minutes=2)
    target_str = target_local.strftime("%Y-%m-%dT%H:%M:%S")
    if sys.platform != "win32":
        return False, {"code": "non_windows_shift_unsupported", "targetLocal": target_str}
    shell = wr.shutil.which("pwsh") or wr.shutil.which("powershell")
    if not shell:
        return False, {"code": "powershell_missing"}
    cmd = (
        "Stop-Service w32time -ErrorAction SilentlyContinue; "
        f"$t = [DateTime]::ParseExact('{target_str}', 'yyyy-MM-ddTHH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture); "
        "Set-Date -Date $t | Out-Null"
    )
    res = ap._run_cmd([shell, "-NoProfile", "-Command", cmd], env=env, timeout=30.0)
    if res.returncode != 0:
        return False, {"returncode": res.returncode, "timedOut": res.timed_out}
    after = ap._probe_python_local_time(python_bin, env, None)
    return True, {"targetLocal": target_str, "afterLocal": after.get("local")}


def _evaluate_held_back_states(
    *,
    state1_manual: dict[str, Any],
    state1_sched_done: bool,
    state1_last_run: dict[str, Any] | None,
    state1_requests: list[dict[str, Any]],
    state1_files_equal: bool,
    state1_same_daemon: bool,
    state1_version_ok: bool,
    state2_manual: dict[str, Any],
    state2_requests: list[dict[str, Any]],
    state2_files_equal: bool,
    state2_same_daemon: bool,
    state2_version_ok: bool,
    state3_manual: dict[str, Any],
    state3_sched_done: bool,
    state3_last_run: dict[str, Any] | None,
    state3_requests: list[dict[str, Any]],
    state3_files_equal: bool,
    state3_same_daemon: bool,
    state3_version_ok: bool,
) -> dict[str, Any]:
    s1_manual_ok = (
        state1_manual.get("returncode") == 0
        and state1_manual.get("ok") is True
        and state1_manual.get("upgraded") is False
        and "already at the track's wheel" in str(state1_manual.get("reason") or "")
    )
    s1_sched_ok = (
        state1_sched_done
        and isinstance(state1_last_run, dict)
        and state1_last_run.get("ok") is True
        and state1_last_run.get("upgraded") is not True
        and state1_last_run.get("wheelInstalled") is not True
    )
    s1_req_ok = _only_manifest_requests(state1_requests, min_count=2)
    s1_checks = {
        "manualCurrent": s1_manual_ok,
        "scheduledOk": s1_sched_ok,
        "requestsOnlySha256sums": s1_req_ok,
        "filesIdentical": state1_files_equal,
        "sameDaemonServes0562": state1_same_daemon,
        "cliVersionWorks": state1_version_ok,
    }

    s2_checks = {
        "manualCheckFailed": state2_manual.get("code") == "UPGRADE_CHECK_FAILED" and state2_manual.get("ok") is not True,
        "requestsOnlySha256sums": _only_manifest_requests(state2_requests, min_count=1),
        "filesIdentical": state2_files_equal,
        "sameDaemonServes0562": state2_same_daemon,
        "cliVersionWorks": state2_version_ok,
    }

    s3_manual_ok = (
        state3_manual.get("returncode") == 0
        and state3_manual.get("ok") is True
        and state3_manual.get("upgraded") is False
        and state3_manual.get("declinedDowngrade") is True
    )
    s3_sched_ok = (
        state3_sched_done
        and isinstance(state3_last_run, dict)
        and state3_last_run.get("ok") is True
        and state3_last_run.get("declinedDowngrade") is True
    )
    s3_checks = {
        "manualDeclinedDowngrade": s3_manual_ok,
        "scheduledDeclinedDowngrade": s3_sched_ok,
        "requestsOnlySha256sums": _only_manifest_requests(state3_requests, min_count=2),
        "filesIdentical": state3_files_equal,
        "sameDaemonServes0562": state3_same_daemon,
        "cliVersionWorks": state3_version_ok,
    }

    failed_s1 = [k for k, v in s1_checks.items() if not v]
    failed_s2 = [k for k, v in s2_checks.items() if not v]
    failed_s3 = [k for k, v in s3_checks.items() if not v]
    all_ok = not failed_s1 and not failed_s2 and not failed_s3
    if all_ok:
        reason = "all 3 held-back server states (0.5.6.2, removed, 0.5.5.7) kept 0.5.6.2 untouched with zero wheel downloads"
    else:
        parts = []
        if failed_s1:
            parts.append(f"state1_0562({','.join(failed_s1)})")
        if failed_s2:
            parts.append(f"state2_removed({','.join(failed_s2)})")
        if failed_s3:
            parts.append(f"state3_0557({','.join(failed_s3)})")
        reason = "held-back failed: " + "; ".join(parts)
    return {
        "status": "PASS" if all_ok else "FAIL",
        "reason": reason,
        "state1Checks": s1_checks,
        "state2Checks": s2_checks,
        "state3Checks": s3_checks,
    }


def _check_intact(mobe_bin: Path, cli_env: dict[str, str], tool_dir: Path, initial_files: dict[str, int], initial_pid: Any, initial_epoch: Any) -> tuple[bool, bool, bool, dict[str, Any], dict[str, Any] | None]:
    current_files = wr._inventory_tool_folder(tool_dir / "mobe")
    files_equal = current_files == initial_files
    d_res, d_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
    daemon = ap._extract_daemon_info(d_payload) if d_res.returncode == 0 else {"running": False}
    same_daemon = (
        daemon.get("running") is True
        and daemon.get("pid") == initial_pid
        and daemon.get("version") == ap.BASELINE_VERSION
        and (not initial_epoch or daemon.get("epoch") == initial_epoch)
    )
    v_res, v_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
    ver = ap._project_version(v_payload, v_res) if v_res.returncode == 0 else {"ok": False, "returncode": v_res.returncode}
    ver_ok = v_res.returncode == 0 and ver.get("packageVersion") == ap.BASELINE_VERSION
    return files_equal, same_daemon, ver_ok, daemon, ver


def _run_held_back(repo_root: Path, step_box: dict[str, str]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "case": "held-back",
        "platform": sys.platform,
        "arch": platform.machine(),
        "status": "FAIL",
        "reason": "",
        "times": {"caseStartedAt": ap._utc_now_iso()},
    }

    step_box["step"] = "fetch_manifests"
    internal_text = _fetch_manifest_text("internal")
    stable_text = _fetch_manifest_text("stable")
    state1_manifest, state2_manifest, state3_manifest, state3_source = _build_held_back_manifests(internal_text, stable_text)
    result["state3ManifestSource"] = state3_source

    base_env = ap._clean_base_env()
    step_box["step"] = "install_baseline"
    ok_base, mobe_bin, tool_dir, result["baselineInstall"] = wr._run_tag_installer(repo_root, base_env, track="stable", uninstall_first=True)
    if not ok_base or mobe_bin is None or tool_dir is None:
        result.update(status="VOID", failedStep="install_baseline", reason="failed to install 0.5.6.2")
        return result

    mobe_home = ap._make_fresh_mobe_home("heldback")
    state_dir = mobe_home / "state"
    cli_env, tool_dir = wr._build_cli_env(base_env, mobe_home)
    tool_python = wr._tool_python_path(tool_dir)
    if not tool_python.is_file():
        tool_python = Path(sys.executable)

    step_box["step"] = "initial_version"
    v_res, v_before = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
    result["initialVersion"] = ap._project_version(v_before, v_res)
    if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != ap.BASELINE_VERSION:
        result.update(status="VOID", failedStep="initial_version", reason="installed version is not 0.5.6.2")
        return result

    step_box["step"] = "set_track"
    t_res, t_payload = ap._run_mobe_json(mobe_bin, ["config", "set", "updateTrack", "internal", "--json"], env=cli_env)
    result["setTrack"] = ap._project_config_set(t_payload, t_res)
    if t_res.returncode != 0 or not isinstance(t_payload, dict) or t_payload.get("value") != "internal":
        result.update(status="FAIL", failedStep="set_track", reason="mobe config set updateTrack internal failed")
        return result

    initial_files = wr._inventory_tool_folder(tool_dir / "mobe")
    result["initialToolFileCount"] = len(initial_files)

    clock_state = ap.ClockShiftState()
    init_attempted = False
    initial_pid: Any = None
    with _HeldBackServer(state1_manifest) as server:
        cli_env["MOBE_DL_BASE"] = server.base_url
        daemon_env = dict(cli_env)
        try:
            step_box["step"] = "clock_shift"
            tz_value = ap._compute_posix_tz_for_target(datetime.now(ap.UTC))
            tz_moved, tz_probe = ap._prove_tz_works(tool_python, cli_env, tz_value)
            expected_local_date: str | None = None
            if tz_moved:
                result["clock"] = {"method": "tz_env", "tzProbe": tz_probe}
                daemon_env["TZ"] = tz_value
                if isinstance(tz_probe.get("targetLocal"), str):
                    expected_local_date = tz_probe["targetLocal"].split("T", 1)[0]
            else:
                clock_ok, clock_state, shift_details = ap._set_system_clock_to_1515(tool_python, cli_env)
                result["clock"] = {"method": "system_clock", "tzProbe": tz_probe, "systemClockShift": shift_details}
                if not clock_ok:
                    result.update(status="BLOCKED", failedStep="clock_shift", reason="could not shift clock before 15:17")
                    return result
                if isinstance(shift_details.get("afterLocal"), str):
                    expected_local_date = shift_details["afterLocal"].split("T", 1)[0]

            step_box["step"] = "init"
            init_attempted = True
            i_res, i_payload = ap._run_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=daemon_env, timeout=180.0)
            result["initResult"] = ap._project_init(i_payload, i_res)
            if i_res.returncode != 0 or not isinstance(i_payload, dict):
                result.update(status="FAIL", failedStep="init", reason="mobe init failed")
                return result

            step_box["step"] = "initial_daemon_status"
            st_res, st_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
            initial_daemon = ap._extract_daemon_info(st_payload)
            result["initialDaemon"] = initial_daemon
            if st_res.returncode != 0 or initial_daemon.get("running") is not True:
                result.update(status="FAIL", failedStep="initial_daemon_status", reason="initial daemon not serving")
                return result
            initial_pid, initial_epoch = initial_daemon.get("pid"), initial_daemon.get("epoch")

            step_box["step"] = "upgrade_status_before"
            up_res, up_before = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            for _ in range(2):
                sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
                if isinstance(sched, dict) and sched.get("nextRunAt"):
                    break
                time.sleep(1.0)
                up_res, up_before = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            result["upgradeStatusBefore"] = ap._project_upgrade_status(up_before, up_res)
            next_ok, next_detail = ap._check_next_run_at(result["upgradeStatusBefore"], expected_local_date)
            if not next_ok:
                result.update(status="VOID", failedStep="upgrade_status_before", reason=next_detail)
                return result

            server.clear_requests()

            step_box["step"] = "state1_manual"
            s1m_res, s1m_payload = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=180.0)
            s1_manual = _project_upgrade_answer(s1m_payload, s1m_res)

            step_box["step"] = "state1_scheduled"
            s1_sched_done, s1_last_run, s1_events = _wait_for_scheduled_completion(state_dir, min_completed_count=1, prev_last_at=None)
            s1_requests = server.clear_requests()
            s1_files_eq, s1_same_d, s1_ver_ok, s1_daemon, s1_ver = _check_intact(mobe_bin, cli_env, tool_dir, initial_files, initial_pid, initial_epoch)
            result["state1HeldAt0562"] = {
                "manual": s1_manual, "scheduledDone": s1_sched_done, "scheduledLastRun": s1_last_run,
                "requests": s1_requests, "daemon": s1_daemon, "version": s1_ver, "filesIdentical": s1_files_eq,
            }

            step_box["step"] = "state2_removed"
            server.set_manifest(state2_manifest)
            s2m_res, s2m_payload = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=180.0)
            s2_manual = _project_upgrade_answer(s2m_payload, s2m_res)
            s2_requests = server.clear_requests()
            s2_files_eq, s2_same_d, s2_ver_ok, s2_daemon, s2_ver = _check_intact(mobe_bin, cli_env, tool_dir, initial_files, initial_pid, initial_epoch)
            result["state2WinRemoved"] = {
                "manual": s2_manual, "requests": s2_requests, "daemon": s2_daemon, "version": s2_ver, "filesIdentical": s2_files_eq,
            }

            step_box["step"] = "state3_0557_manual"
            server.set_manifest(state3_manifest)
            s3m_res, s3m_payload = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=180.0)
            s3_manual = _project_upgrade_answer(s3m_payload, s3m_res)

            step_box["step"] = "state3_0557_scheduled"
            prev_completed = len(s1_events.get("completed") or [])
            prev_last_at = s1_last_run.get("at") if isinstance(s1_last_run, dict) else None
            up2_res, up2 = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            next_run_str = (up2.get("scheduler") or {}).get("nextRunAt") if isinstance(up2, dict) else None
            s3_shift_info: dict[str, Any] = {"nextRunAt": next_run_str}
            s3_sched_done = False
            s3_last_run: dict[str, Any] | None = None
            if isinstance(next_run_str, str) and next_run_str:
                try:
                    next_dt = datetime.fromisoformat(next_run_str)
                except ValueError:
                    next_dt = None
                if next_dt is not None:
                    shifted_ok, sh_detail = _shift_clock_before(next_dt, tool_python, cli_env)
                    s3_shift_info.update(shiftedOk=shifted_ok, **sh_detail)
                    if shifted_ok:
                        s3_sched_done, s3_last_run, _ = _wait_for_scheduled_completion(state_dir, min_completed_count=prev_completed + 1, prev_last_at=prev_last_at)
            s3_requests = server.clear_requests()
            s3_files_eq, s3_same_d, s3_ver_ok, s3_daemon, s3_ver = _check_intact(mobe_bin, cli_env, tool_dir, initial_files, initial_pid, initial_epoch)
            result["state3Downgrade0557"] = {
                "manual": s3_manual, "clockShift": s3_shift_info, "scheduledDone": s3_sched_done,
                "scheduledLastRun": s3_last_run, "requests": s3_requests, "daemon": s3_daemon,
                "version": s3_ver, "filesIdentical": s3_files_eq,
            }

            verdict = _evaluate_held_back_states(
                state1_manual=s1_manual, state1_sched_done=s1_sched_done, state1_last_run=s1_last_run,
                state1_requests=s1_requests, state1_files_equal=s1_files_eq, state1_same_daemon=s1_same_d, state1_version_ok=s1_ver_ok,
                state2_manual=s2_manual, state2_requests=s2_requests, state2_files_equal=s2_files_eq,
                state2_same_daemon=s2_same_d, state2_version_ok=s2_ver_ok,
                state3_manual=s3_manual, state3_sched_done=s3_sched_done, state3_last_run=s3_last_run,
                state3_requests=s3_requests, state3_files_equal=s3_files_eq, state3_same_daemon=s3_same_d, state3_version_ok=s3_ver_ok,
            )
            result.update(verdict)
            return result
        finally:
            if init_attempted:
                wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
                if wr._is_pid_alive(initial_pid):
                    wr._kill_pid(initial_pid, base_env)
                if result["status"] != "PASS":
                    result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)
            ap._restore_system_clock(clock_state, base_env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Windows 0.5.6.2 held-back SHA256SUMS server controls.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    args = parser.parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")

    step_box = {"step": "setup"}
    try:
        outcome = _run_held_back(repo_root, step_box)
    except Exception as error:
        outcome = {
            "case": "held-back", "platform": sys.platform, "arch": platform.machine(), "status": "FAIL",
            "failedStep": step_box["step"], "errorType": type(error).__name__,
            "reason": f"unexpected {type(error).__name__} at step {step_box['step']}",
            "times": {"caseStartedAt": ap._utc_now_iso()},
        }
    ap._append_result(results_path, outcome)
    ap._write_summary([outcome])
    return 0 if outcome.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
