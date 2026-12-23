#!/usr/bin/env python3
# Probe: can the server keep an older Windows client (0.5.6.2, 0.5.6.1, or
# 0.5.5.7) safe and quiet by holding back, removing, or downgrading the
# win_amd64 line in SHA256SUMS?
# - One case per run: `--baseline <0.5.6.2|0.5.6.1|0.5.5.7>` and
#   `--server-line <0.5.6.2|removed|0.5.5.7>`.
# - Fresh install of `--baseline` using its own tag's `install.ps1` (with
#   `PSMODULEPATH` removed): 0.5.6.2 installs from public https://dl.hyprial.com;
#   0.5.6.1 and 0.5.5.7 download their public wheel from
#   https://dl.hyprial.com/wheel/stable/ (verifying the known 0.5.5.7 digest)
#   and install through a temporary loopback mirror before switching the server
#   to hold NO wheels at all.
# - Sets `updateTrack internal`, shifts the clock once before 15:17 using the
#   existing proven clock helper, runs ONE manual `mobe daemon upgrade --json`
#   and ONE scheduled 15:17 run, and evaluates `safe` and `quiet` verdicts.
# - Public output discipline: named fields only, no env printed, no raw
#   stdout/stderr, no local paths, no raw/redacted log files.
"""Single-case Windows held-back SHA256SUMS safety and quietness probe."""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import platform
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap
import manual_update_probe as mp
import windows_update_recovery_probe as wr

SCHEDULE_WAIT_SECONDS = 8 * 60.0
POLL_INTERVAL_SECONDS = 3.0
WIN_LINE_RE = re.compile(r"^[0-9a-fA-F]{64}\s+\*?mobe-[^\s]+-win_amd64\.whl\s*$")
WIN_0557_SHA256 = "426dc22e34038f6384bc1033a99b9919af22a5ee09da260e3507b2c117ae2a0c"
WIN_0557_WHEEL = "mobe-0.5.5.7-cp312-abi3-win_amd64.whl"
WIN_0557_LINE = f"{WIN_0557_SHA256}  {WIN_0557_WHEEL}"
KNOWN_DIGESTS: dict[str, str] = {"0.5.5.7": WIN_0557_SHA256}
ALERT_SOURCES = (
    "state/upgrade-restart-failed.json",
    "state/autoupdate-last.json (notification, warning)",
    "daemon.status (daemon.systemNotices)",
    "state/logs/daemon.jsonl (event contains alert or notice)",
)


class _LoopbackChannelServer:
    """Loopback HTTP server that can seed a baseline wheel, then serve SHA256SUMS only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._routes: dict[str, bytes] = {}
        self._requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def set_routes(self, routes: dict[str, bytes]) -> None:
        with self._lock:
            self._routes = dict(routes)

    def clear_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            snap = list(self._requests)
            self._requests.clear()
            return snap

    def __enter__(self) -> _LoopbackChannelServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                with parent._lock:
                    body = parent._routes.get(path)
                    status = 200 if body is not None else 404
                    parent._requests.append({"method": "GET", "path": path, "status": status})
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                ctype = "application/octet-stream" if path.endswith(".whl") else "text/plain; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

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


def _fetch_bytes(url: str, *, timeout: float = 300.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "mobe-autoupdate-probe"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _fetch_manifest_text(track: str) -> str:
    return _fetch_bytes(f"{ap.DEFAULT_INSTALL_BASE}/wheel/{track}/SHA256SUMS", timeout=ap.MANIFEST_TIMEOUT_SECONDS).decode("utf-8")


def _extract_win_line(manifest: str) -> str | None:
    for raw in manifest.splitlines():
        line = raw.strip()
        if WIN_LINE_RE.fullmatch(line):
            return line
    return None


def _build_server_manifest(internal_text: str, stable_text: str, server_line: str) -> str:
    other_lines = [raw.strip() for raw in internal_text.splitlines() if raw.strip() and not WIN_LINE_RE.fullmatch(raw.strip())]
    if not other_lines:
        raise RuntimeError("public internal SHA256SUMS missing non-Windows lines")
    if server_line == "removed":
        return "\n".join(other_lines) + "\n"
    if server_line == "0.5.6.2":
        stable_win = _extract_win_line(stable_text)
        if stable_win is None or "mobe-0.5.6.2-" not in stable_win:
            raise RuntimeError("public stable SHA256SUMS does not contain a 0.5.6.2 win_amd64 line")
        return "\n".join([*other_lines, stable_win]) + "\n"
    if server_line == "0.5.5.7":
        return "\n".join([*other_lines, WIN_0557_LINE]) + "\n"
    raise ValueError(f"unsupported server_line: {server_line!r}")


def _download_historical_win_wheel(version: str) -> tuple[str, bytes, str]:
    last_error: Exception | None = None
    for tag in ("cp312-abi3", "py3-none"):
        name = f"mobe-{version}-{tag}-win_amd64.whl"
        url = f"{ap.DEFAULT_INSTALL_BASE}/wheel/stable/{name}"
        try:
            data = _fetch_bytes(url, timeout=300.0)
        except urllib.error.HTTPError as err:
            last_error = err
            if err.code == 404:
                continue
            raise
        digest = hashlib.sha256(data).hexdigest().lower()
        expected = KNOWN_DIGESTS.get(version)
        if expected is not None and digest != expected:
            raise RuntimeError(f"digest mismatch for {name}: got {digest[:12]}, expected {expected[:12]}")
        return name, data, digest
    raise RuntimeError(f"could not download win_amd64 wheel for {version} from public stable folder ({type(last_error).__name__})")


def _install_baseline_version(
    repo_root: Path, base_env: dict[str, str], *, baseline: str, server: _LoopbackChannelServer
) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    uv_path, tool_bin_dir, tool_dir = ap._resolve_uv_paths(base_env)
    env = ap._prepend_path(base_env, [tool_bin_dir, uv_path.parent])
    ap._receipt_path(env).unlink(missing_ok=True)
    ap._run_cmd([str(uv_path), "tool", "uninstall", "mobe"], env=env, timeout=60.0)

    tag = f"v{baseline}"
    installer_name = "install.ps1" if sys.platform == "win32" else "install.sh"
    git_res = ap._run_cmd(["git", "show", f"{tag}:{installer_name}"], env=ap._clean_base_env(), cwd=repo_root, timeout=30.0)
    if git_res.returncode != 0 or not git_res.stdout:
        return False, None, None, {"ok": False, "returncode": git_res.returncode, "code": "tag_installer_missing"}

    dl_base = ap.DEFAULT_INSTALL_BASE
    seed_info: dict[str, Any] = {"source": "public_stable"}
    if baseline != "0.5.6.2":
        wheel_name, wheel_bytes, digest = _download_historical_win_wheel(baseline)
        manifest_bytes = f"{digest}  {wheel_name}\n".encode("utf-8")
        server.set_routes({
            "/wheel/stable/SHA256SUMS": manifest_bytes,
            f"/wheel/stable/{wheel_name}": wheel_bytes,
        })
        dl_base = server.base_url
        seed_info = {"source": "loopback_from_public_stable", "wheel": wheel_name, "digestChecked": baseline in KNOWN_DIGESTS}

    install_env = {**env, "MOBE_TRACK": "stable", "MOBE_DL_BASE": dl_base}
    if sys.platform == "win32":
        install_env = {k: v for k, v in install_env.items() if k.upper() != "PSMODULEPATH"}
    with tempfile.TemporaryDirectory(prefix=f"mobe-inst-{baseline}-") as raw_tmp:
        installer_path = Path(raw_tmp) / installer_name
        installer_path.write_text(git_res.stdout, encoding="utf-8", newline="\n")
        if sys.platform == "win32":
            shell = shutil.which("powershell") or shutil.which("pwsh")
            if not shell:
                return False, None, None, {"ok": False, "returncode": 127, "code": "powershell_missing"}
            argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer_path)]
        else:
            argv = ["sh", str(installer_path)]
        completed = ap._run_cmd(argv, env=install_env, timeout=ap.INSTALL_TIMEOUT_SECONDS)

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode, "timedOut": completed.timed_out, **seed_info}
    if (install_line := wr._extract_install_line(completed.stdout, completed.stderr)) is not None:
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


def _project_upgrade_answer(payload: dict[str, Any] | None, res: ap.CmdResult) -> dict[str, Any]:
    out = mp._project_manual_upgrade(payload, res)
    if isinstance(payload, dict) and (reason := ap._sanitize_free_text(payload.get("reason"))) is not None:
        out["reason"] = reason
    return out


def _wait_for_scheduled_completion(state_dir: Path) -> tuple[bool, dict[str, Any] | None, dict[str, Any] | None]:
    deadline = time.monotonic() + SCHEDULE_WAIT_SECONDS
    last_file = state_dir / "autoupdate-last.json"
    raw_last: dict[str, Any] | None = None
    proj_last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        events = ap._find_scheduler_events(state_dir)
        raw_last = ap._read_json_file(last_file)
        proj_last = ap._project_last_run(raw_last)
        started_ok = events.get("startedSchedule") is not None
        completed_ok = bool(events.get("completed"))
        if started_ok and completed_ok and isinstance(proj_last, dict):
            return True, proj_last, raw_last
        if events.get("skipped") or events.get("failed"):
            return False, proj_last, raw_last
        time.sleep(POLL_INTERVAL_SECONDS)
    return False, proj_last, raw_last


def _inspect_quietness(
    *, state_dir: Path, raw_last_run: dict[str, Any] | None, raw_daemon_status: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    logs_dir = state_dir / "logs"
    error_count = 0
    error_events: set[str] = set()
    notice_events: set[str] = set()
    if logs_dir.is_dir():
        for path in sorted(p for p in logs_dir.rglob("daemon.jsonl*") if p.is_file()):
            for entry in ap._iter_jsonl_dicts(path):
                ev = entry.get("event")
                ev_name = ev if isinstance(ev, str) else "unknown"
                if entry.get("level") in ("error", "critical"):
                    error_count += 1
                    error_events.add(ev_name)
                if "alert" in ev_name.lower() or "notice" in ev_name.lower():
                    notice_events.add(ev_name)

    failure_marker = (state_dir / "upgrade-restart-failed.json").is_file()
    last_notification = isinstance(raw_last_run, dict) and bool(raw_last_run.get("notification"))
    last_warning = isinstance(raw_last_run, dict) and bool(raw_last_run.get("warning"))
    daemon_obj = raw_daemon_status.get("daemon") if isinstance(raw_daemon_status, dict) else None
    sys_notices = daemon_obj.get("systemNotices") if isinstance(daemon_obj, dict) else None
    notice_count = 0
    if isinstance(sys_notices, dict):
        notice_count = sum(v for v in sys_notices.values() if type(v) is int and v > 0)
    elif isinstance(sys_notices, list):
        notice_count = len(sys_notices)

    any_alert = failure_marker or last_notification or last_warning or notice_count > 0 or bool(notice_events)
    daemon_errors = {"count": error_count, "eventNames": sorted(error_events)}
    alerts = {
        "checked": list(ALERT_SOURCES),
        "failureMarkerPresent": failure_marker,
        "lastRunHasNotification": last_notification,
        "lastRunHasWarning": last_warning,
        "systemNoticesCount": notice_count,
        "daemonNoticeEvents": sorted(notice_events),
        "anyRecorded": any_alert,
    }
    return daemon_errors, alerts


def _evaluate_held_back_case(
    *,
    baseline: str,
    server_line: str,
    manual: dict[str, Any],
    scheduled_done: bool,
    last_run: dict[str, Any] | None,
    requests: list[dict[str, Any]],
    tool_files_changed: bool,
    same_daemon_serves_baseline: bool,
    cli_version_works: bool,
    daemon_errors: dict[str, Any],
    alerts: dict[str, Any],
) -> dict[str, Any]:
    requested_paths = [row.get("path") for row in requests]
    manifest_count = sum(1 for p in requested_paths if p == "/wheel/internal/SHA256SUMS")
    wheel_requested = any(isinstance(p, str) and p != "/wheel/internal/SHA256SUMS" for p in requested_paths)

    safe_checks = {
        "toolFilesUnchanged": not tool_files_changed,
        "noWheelRequested": not wheel_requested,
        "manifestRequestedAtLeastTwice": manifest_count >= 2,
        "sameDaemonServesBaseline": same_daemon_serves_baseline,
        "cliVersionWorks": cli_version_works,
    }
    safe = all(safe_checks.values())

    manual_no_error = manual.get("returncode") == 0 and manual.get("ok") is True and not manual.get("code")
    sched_no_error = scheduled_done and isinstance(last_run, dict) and last_run.get("ok") is True
    quiet_checks = {
        "manualNoError": manual_no_error,
        "scheduledLastRunOk": sched_no_error,
        "zeroDaemonErrorEvents": daemon_errors.get("count") == 0,
        "noAlertOrNotice": alerts.get("anyRecorded") is False,
    }
    quiet = all(quiet_checks.values())

    if server_line == "removed":
        mode_checks = {
            "manualCheckFailed": manual.get("code") == "UPGRADE_CHECK_FAILED" and manual.get("ok") is not True,
            "scheduledRan": scheduled_done,
        }
        passed = safe and all(mode_checks.values())
    elif server_line == baseline:
        mode_checks = {
            "manualAlreadyCurrent": (
                manual.get("upgraded") is False
                and "already at the track's wheel" in str(manual.get("reason") or "")
            ),
            "scheduledNotInstalled": isinstance(last_run, dict) and last_run.get("upgraded") is not True and last_run.get("wheelInstalled") is not True,
        }
        passed = safe and quiet and all(mode_checks.values())
    else:
        mode_checks = {
            "manualDeclinedDowngrade": manual.get("upgraded") is False and manual.get("declinedDowngrade") is True,
            "scheduledDeclinedDowngrade": isinstance(last_run, dict) and last_run.get("declinedDowngrade") is True,
        }
        passed = safe and quiet and all(mode_checks.values())

    failed = [
        *(f"safe.{k}" for k, v in safe_checks.items() if not v),
        *(f"quiet.{k}" for k, v in quiet_checks.items() if not v and server_line != "removed"),
        *(f"mode.{k}" for k, v in mode_checks.items() if not v),
    ]
    if passed:
        reason = f"baseline={baseline} server_line={server_line}: safe={safe}, quiet={quiet} (expected)"
    else:
        reason = f"baseline={baseline} server_line={server_line}: safe={safe}, quiet={quiet}; failed: {', '.join(failed)}"
    return {
        "status": "PASS" if passed else "FAIL",
        "safe": safe,
        "quiet": quiet,
        "safeChecks": safe_checks,
        "quietChecks": quiet_checks,
        "modeChecks": mode_checks,
        "reason": reason,
    }


def _run_held_back_case(repo_root: Path, *, baseline: str, server_line: str, step_box: dict[str, str]) -> dict[str, Any]:
    case_id = f"held-back-{baseline}-{server_line}"
    result: dict[str, Any] = {
        "case": case_id,
        "baseline": baseline,
        "serverLine": server_line,
        "platform": sys.platform,
        "arch": platform.machine(),
        "status": "FAIL",
        "safe": False,
        "quiet": False,
        "reason": "",
        "times": {"caseStartedAt": ap._utc_now_iso()},
        "unsupportedCommands": [],
    }

    step_box["step"] = "fetch_manifests"
    internal_text = _fetch_manifest_text("internal")
    stable_text = _fetch_manifest_text("stable")
    test_manifest = _build_server_manifest(internal_text, stable_text, server_line)

    base_env = ap._clean_base_env()
    clock_state = ap.ClockShiftState()
    init_attempted = False
    initial_pid: Any = None

    with _LoopbackChannelServer() as server:
        step_box["step"] = "install_baseline"
        ok_base, mobe_bin, tool_dir, result["baselineInstall"] = _install_baseline_version(
            repo_root, base_env, baseline=baseline, server=server
        )
        if not ok_base or mobe_bin is None or tool_dir is None:
            result.update(status="VOID", failedStep="install_baseline", reason=f"failed to install baseline {baseline}")
            return result

        server.set_routes({"/wheel/internal/SHA256SUMS": test_manifest.encode("utf-8")})
        server.clear_requests()

        mobe_home = ap._make_fresh_mobe_home("heldback")
        state_dir = mobe_home / "state"
        cli_env, tool_dir = wr._build_cli_env(base_env, mobe_home)
        tool_python = wr._tool_python_path(tool_dir)
        if not tool_python.is_file():
            tool_python = Path(sys.executable)

        step_box["step"] = "initial_version"
        v_res, v_before = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
        result["initialVersion"] = ap._project_version(v_before, v_res)
        if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != baseline:
            result.update(status="VOID", failedStep="initial_version", reason=f"installed version is not {baseline}")
            return result

        step_box["step"] = "set_track"
        t_res, t_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "updateTrack", "internal", "--json"], env=cli_env)
        result["setTrack"] = ap._project_config_set(t_payload, t_res)
        if t_res.returncode != 0 or not isinstance(t_payload, dict) or t_payload.get("value") != "internal":
            result["unsupportedCommands"].append("config set updateTrack")
            receipt_file = ap._receipt_path(cli_env)
            raw_r = ap._read_json_file(receipt_file)
            if isinstance(raw_r, dict) and isinstance(raw_r.get("install"), dict):
                raw_r["install"]["track"] = "internal"
                import json

                receipt_file.write_text(json.dumps(raw_r, separators=(",", ":")) + "\n", encoding="utf-8")
            else:
                result.update(status="VOID", failedStep="set_track", reason="could not set receipt track to internal")
                return result

        initial_files = wr._inventory_tool_folder(tool_dir / "mobe")
        result["initialToolFileCount"] = len(initial_files)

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
            i_res, i_payload = wr._safe_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=daemon_env, timeout=180.0)
            result["initResult"] = ap._project_init(i_payload, i_res)
            if i_res.returncode != 0 or not isinstance(i_payload, dict):
                result.update(status="FAIL", failedStep="init", exitCode=i_res.returncode, reason="mobe init failed")
                return result

            step_box["step"] = "initial_daemon_status"
            st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
            initial_daemon = ap._extract_daemon_info(st_payload)
            result["initialDaemon"] = initial_daemon
            if st_res.returncode != 0 or initial_daemon.get("running") is not True:
                result.update(status="FAIL", failedStep="initial_daemon_status", exitCode=st_res.returncode, reason="initial daemon not serving")
                return result
            initial_pid, initial_epoch = initial_daemon.get("pid"), initial_daemon.get("epoch")

            step_box["step"] = "upgrade_status_before"
            up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            for _ in range(2):
                sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
                if isinstance(sched, dict) and sched.get("nextRunAt"):
                    break
                time.sleep(1.0)
                up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            if up_res.returncode != 0 or not isinstance(up_before, dict):
                result["unsupportedCommands"].append("daemon upgrade status")
            else:
                result["upgradeStatusBefore"] = ap._project_upgrade_status(up_before, up_res)
                next_ok, next_detail = ap._check_next_run_at(result["upgradeStatusBefore"], expected_local_date)
                if not next_ok:
                    result.update(status="VOID", failedStep="upgrade_status_before", reason=next_detail)
                    return result

            server.clear_requests()

            step_box["step"] = "manual_upgrade"
            m_res, m_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=180.0)
            manual_proj = _project_upgrade_answer(m_payload, m_res)
            result["manual"] = manual_proj

            step_box["step"] = "scheduled_upgrade"
            sched_done, last_run_proj, raw_last_run = _wait_for_scheduled_completion(state_dir)
            requests = server.clear_requests()

            step_box["step"] = "verify_after"
            after_files = wr._inventory_tool_folder(tool_dir / "mobe")
            tool_files_changed = after_files != initial_files
            d_res, raw_d_status = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
            final_daemon = ap._extract_daemon_info(raw_d_status) if d_res.returncode == 0 else {"running": False}
            same_daemon = (
                final_daemon.get("running") is True
                and final_daemon.get("pid") == initial_pid
                and final_daemon.get("version") == baseline
                and (not initial_epoch or final_daemon.get("epoch") == initial_epoch)
            )
            fv_res, fv_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            final_version = ap._project_version(fv_payload, fv_res) if fv_res.returncode == 0 else {"ok": False, "returncode": fv_res.returncode}
            cli_version_works = fv_res.returncode == 0 and final_version.get("packageVersion") == baseline
            daemon_errors, alerts = _inspect_quietness(
                state_dir=state_dir, raw_last_run=raw_last_run, raw_daemon_status=raw_d_status
            )

            result.update(
                scheduled={"done": sched_done, "lastRun": last_run_proj},
                requestedFiles=requests,
                toolFilesChanged=tool_files_changed,
                afterToolFileCount=len(after_files),
                toolFileDiff={k: v[:20] if isinstance(v, list) else v for k, v in wr._diff_tool_inventory(initial_files, after_files, mobe_exe_before=True, mobe_exe_after=mobe_bin.is_file()).items()},
                finalDaemon=final_daemon,
                finalVersion=final_version,
                daemonErrorEvents=daemon_errors,
                alertsAndNotices=alerts,
            )
            verdict = _evaluate_held_back_case(
                baseline=baseline, server_line=server_line, manual=manual_proj,
                scheduled_done=sched_done, last_run=last_run_proj, requests=requests,
                tool_files_changed=tool_files_changed, same_daemon_serves_baseline=same_daemon,
                cli_version_works=cli_version_works, daemon_errors=daemon_errors, alerts=alerts,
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


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Single-case Windows held-back SHA256SUMS probe.")
    parser.add_argument("--baseline", required=True, choices=("0.5.6.2", "0.5.6.1", "0.5.5.7"), help="Baseline mobe version to install.")
    parser.add_argument("--server-line", required=True, choices=("0.5.6.2", "removed", "0.5.5.7"), help="win_amd64 line state in served SHA256SUMS.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")

    step_box = {"step": "setup"}
    try:
        outcome = _run_held_back_case(repo_root, baseline=args.baseline, server_line=args.server_line, step_box=step_box)
    except Exception as error:
        outcome = {
            "case": f"held-back-{args.baseline}-{args.server_line}",
            "baseline": args.baseline,
            "serverLine": args.server_line,
            "platform": sys.platform,
            "arch": platform.machine(),
            "status": "FAIL",
            "safe": False,
            "quiet": False,
            "failedStep": step_box["step"],
            "errorType": type(error).__name__,
            "reason": f"unexpected {type(error).__name__} at step {step_box['step']}",
            "times": {"caseStartedAt": ap._utc_now_iso()},
        }
    ap._append_result(results_path, outcome)
    ap._write_summary([outcome])
    return 0 if outcome.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
