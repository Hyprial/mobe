#!/usr/bin/env python3
# Probe: real cross-version Windows update through the newer staged updater,
# with and without a long-lived process from the tool folder's python.exe.
# - Baseline: internal build 0.5.6.3+gce98c1e (downloaded from public
#   https://dl.hyprial.com/wheel/internal/, SHA-256 verified against the pinned
#   digest, served alone on a loopback HTTP server and installed with the
#   public https://dl.hyprial.com/install.ps1).
# - Target: the current public internal build on https://dl.hyprial.com. If it
#   matches the baseline version or SHA-256, the run returns VOID immediately.
# - Cases (--case):
#   1. scheduled-clean: scheduled 15:17 update, daemon only.
#   2. scheduled-with-agent: scheduled 15:17 update with one long-lived
#      python.exe process started from the baseline tool folder before update.
#   3. manual-with-agent: manual `mobe daemon upgrade --json` with one
#      long-lived python.exe process started from the baseline tool folder.
# - PASS requires: receipt, `mobe version`, and a new daemon (new PID/epoch) on
#   the target version; strict home data integrity (settings.json, identity,
#   and SQLite PRAGMA integrity_check); and for with-agent cases, the extra
#   process is still running after the update.
# - On failure, records separate field `oldStillWorks` (files identical, daemon
#   still serving baseline, baseline commands still work).
# - Records `.mobe-upgrade-*` entries beside the tool folder (names, count,
#   size) right after the update and again after ending the extra process and
#   running one more manual `mobe daemon upgrade --json`.
# - Public output discipline: named fields only, no env printed, no raw
#   stdout/stderr, no absolute paths, no command lines, no raw/redacted logs.
"""Windows cross-version staged-updater probe (clean and with-agent cases)."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from functools import partial
import hashlib
from http.server import ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap
import manual_update_probe as mp
import windows_update_recovery_probe as wr
import windows_user_steps_probe as wusp

BASELINE_VERSION = "0.5.6.3+gce98c1e"
BASELINE_SHA256 = "5e1a257fd2c5b944cbb151ff901401fd829ed7d5aa261f46f858ccc901178d5b"
BASELINE_WHEEL_CANDIDATES = (
    f"mobe-{BASELINE_VERSION}-cp312-abi3-win_amd64.whl",
    f"mobe-{BASELINE_VERSION}-py3-none-win_amd64.whl",
)
TARGET_TRACK = "internal"
DOWNLOAD_TIMEOUT_SECONDS = 300.0
FOLLOWUP_UPGRADE_TIMEOUT_SECONDS = 180.0
_UPGRADE_STAGE_PREFIX = ".mobe-upgrade-"
_EPHEMERAL_STATE_FILES = frozenset({
    "state/daemon.json",
    "state/pending-restart.json",
    "state/autoupdate-last.json",
})


def _download_baseline_wheel(dest_dir: Path, *, dl_base: str = ap.DEFAULT_INSTALL_BASE) -> tuple[Path | None, dict[str, Any]]:
    base = dl_base.rstrip("/")
    last_status: int | None = None
    for name in BASELINE_WHEEL_CANDIDATES:
        url = f"{base}/wheel/{TARGET_TRACK}/{quote(name, safe='')}"
        req = urllib.request.Request(url, headers={"User-Agent": "mobe-autoupdate-probe"})
        try:
            with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_SECONDS) as resp:
                data = resp.read()
        except HTTPError as exc:
            last_status = exc.code
            if exc.code == 404:
                continue
            return None, {"ok": False, "wheel": name, "httpStatus": exc.code, "code": "baseline_download_http_error"}
        except Exception as exc:
            return None, {"ok": False, "wheel": name, "errorType": type(exc).__name__, "code": "baseline_download_failed"}
        actual_sha = hashlib.sha256(data).hexdigest().lower()
        if actual_sha != BASELINE_SHA256:
            return None, {"ok": False, "wheel": name, "sha256Match": False, "code": "baseline_sha256_mismatch"}
        wheel_path = dest_dir / name
        wheel_path.write_bytes(data)
        return wheel_path, {"ok": True, "wheel": name, "sha256Match": True, "sizeBytes": len(data)}
    return None, {"ok": False, "httpStatus": last_status, "code": "baseline_wheel_not_found"}


class _LoopbackSingleWheelServer:
    """Serve a single verified wheel under /wheel/<track>/ on 127.0.0.1."""

    def __init__(self, wheel_path: Path, sha256: str, *, track: str = TARGET_TRACK) -> None:
        self._wheel_path = wheel_path
        self._sha256 = sha256.lower()
        self._track = track
        self._stage: tempfile.TemporaryDirectory[str] | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def __enter__(self) -> _LoopbackSingleWheelServer:
        self._stage = tempfile.TemporaryDirectory(prefix="mobe-baseline-srv-")
        track_dir = Path(self._stage.name) / "wheel" / self._track
        track_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self._wheel_path, track_dir / self._wheel_path.name)
        (track_dir / "SHA256SUMS").write_text(f"{self._sha256}  {self._wheel_path.name}\n", encoding="utf-8")
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), partial(ap._QuietHandler, directory=self._stage.name))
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
        if self._stage is not None:
            self._stage.cleanup()


def _install_baseline_with_public_installer(
    base_env: dict[str, str], *, loopback_dl_base: str, installer_base: str = ap.DEFAULT_INSTALL_BASE
) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    uv_path, tool_bin_dir, tool_dir = ap._resolve_uv_paths(base_env)
    ap._receipt_path(base_env).unlink(missing_ok=True)
    wr._safe_run_cmd([str(uv_path), "tool", "uninstall", "mobe"], env=base_env, timeout=60.0)
    install_env = {
        **ap._prepend_path(base_env, [tool_bin_dir, uv_path.parent]),
        "MOBE_TRACK": TARGET_TRACK,
        "MOBE_DL_BASE": loopback_dl_base,
    }
    install_env = {k: v for k, v in install_env.items() if k.upper() != "PSMODULEPATH"}

    installer_url = f"{installer_base.rstrip('/')}/install.ps1"
    try:
        req = urllib.request.Request(installer_url, headers={"User-Agent": "mobe-autoupdate-probe"})
        with urllib.request.urlopen(req, timeout=ap.MANIFEST_TIMEOUT_SECONDS) as resp:
            script_text = resp.read().decode("utf-8")
    except Exception as exc:
        return False, None, None, {"ok": False, "code": "public_installer_download_failed", "errorType": type(exc).__name__}

    with tempfile.TemporaryDirectory(prefix="mobe-public-installer-") as raw_tmp:
        installer_path = Path(raw_tmp) / "install.ps1"
        installer_path.write_text(script_text, encoding="utf-8", newline="\n")
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            return False, None, None, {"ok": False, "returncode": 127, "code": "powershell_missing"}
        completed = wr._safe_run_cmd(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer_path)],
            env=install_env,
            timeout=ap.INSTALL_TIMEOUT_SECONDS,
        )

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode, "timedOut": completed.timed_out}
    if completed.returncode != 0:
        err_tail = completed.stderr.rpartition("mobe install:")[2] or wr._last_stderr_line(completed.stderr) or ""
        info["error"] = ap._sanitize_free_text(err_tail)
        return False, None, None, info
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    if not mobe_bin.is_file():
        info.update(ok=False, code="mobe_executable_missing")
        return False, None, None, info
    return True, mobe_bin, tool_dir, info


def _entry_stats(path: Path) -> tuple[int, int]:
    if path.is_symlink() or path.is_file():
        try:
            return 1, path.lstat().st_size
        except OSError:
            return 1, 0
    if not path.is_dir():
        return 0, 0
    files, total_bytes = 0, 0
    for item in path.rglob("*"):
        if item.is_file() and not item.is_symlink():
            files += 1
            try:
                total_bytes += item.stat().st_size
            except OSError:
                continue
    return files, total_bytes


def _scan_upgrade_leftovers(tool_dir: Path) -> dict[str, Any]:
    if not tool_dir.is_dir():
        return {"count": 0, "totalSizeBytes": 0, "entries": []}
    entries: list[dict[str, Any]] = []
    total_size = 0
    for item in sorted(tool_dir.glob(f"{_UPGRADE_STAGE_PREFIX}*"), key=lambda p: p.name):
        file_count, size_bytes = _entry_stats(item)
        total_size += size_bytes
        entries.append({
            "name": item.name,
            "kind": "dir" if item.is_dir() and not item.is_symlink() else "file",
            "fileCount": file_count,
            "sizeBytes": size_bytes,
        })
    return {"count": len(entries), "totalSizeBytes": total_size, "entries": entries}


def _snapshot_durable_home_data(mobe_home: Path) -> dict[str, bytes]:
    raw = wr._snapshot_home_data(mobe_home)
    return {k: v for k, v in raw.items() if k not in _EPHEMERAL_STATE_FILES}


def _evaluate_old_still_works(
    *,
    files_before: dict[str, int],
    files_after: dict[str, int],
    mobe_exe_before: bool,
    mobe_exe_after: bool,
    status_res: ap.CmdResult,
    status_daemon: dict[str, Any],
    version_res: ap.CmdResult,
    version_payload: dict[str, Any] | None,
    upgrade_status_res: ap.CmdResult,
    upgrade_status_payload: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    diff = wr._diff_tool_inventory(files_before, files_after, mobe_exe_before=mobe_exe_before, mobe_exe_after=mobe_exe_after)
    files_identical = (
        mobe_exe_after
        and diff["missingCount"] == 0
        and diff["addedCount"] == 0
        and diff["sizeChangedCount"] == 0
    )
    daemon_serving = (
        status_res.returncode == 0
        and status_daemon.get("running") is True
        and status_daemon.get("version") == BASELINE_VERSION
    )
    version_ok = (
        version_res.returncode == 0
        and isinstance(version_payload, dict)
        and version_payload.get("packageVersion") == BASELINE_VERSION
    )
    upgrade_status_ok = (
        upgrade_status_res.returncode == 0
        and isinstance(upgrade_status_payload, dict)
        and upgrade_status_payload.get("ok") is True
    )
    commands_work = version_ok and upgrade_status_ok
    old_works = bool(files_identical and daemon_serving and commands_work)
    detail = {
        "filesIdentical": files_identical,
        "daemonServing": daemon_serving,
        "commandsWork": commands_work,
        "versionOk": version_ok,
        "upgradeStatusOk": upgrade_status_ok,
        "toolFileDiffSummary": {k: diff[k] for k in ("beforeCount", "afterCount", "missingCount", "addedCount", "sizeChangedCount", "firstMissingOrChanged")},
    }
    return old_works, detail


def _poll_manual_post_upgrade(
    *,
    mobe_bin: Path,
    cli_env: dict[str, str],
    target: ap.TargetWheel,
    initial_pid: Any,
    initial_epoch: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any], dict[str, bool]]:
    receipt_file = ap._receipt_path(cli_env)
    deadline = time.monotonic() + wr.POST_WAIT_TIMEOUT_SECONDS
    final_receipt: dict[str, Any] | None = None
    final_version: dict[str, Any] | None = None
    final_daemon: dict[str, Any] = {}
    checks = {"receiptMatchesTarget": False, "cliVersionMatchesTarget": False, "differentDaemonServesTarget": False}
    while True:
        final_receipt = ap._project_receipt(ap._read_json_file(receipt_file))
        v_res, v_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        final_version = ap._project_version(v_payload, v_res)
        d_res, d_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        final_daemon = ap._extract_daemon_info(d_payload) if d_res.returncode == 0 else {}

        receipt_ok = (
            isinstance(final_receipt, dict)
            and final_receipt.get("version") == target.version
            and final_receipt.get("sha256") == target.sha256
        )
        version_ok = v_res.returncode == 0 and isinstance(final_version, dict) and final_version.get("packageVersion") == target.version
        new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
        different_proc = (
            isinstance(new_pid, int)
            and new_pid > 0
            and new_pid != initial_pid
            and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
        )
        daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target.version and different_proc
        checks = {
            "receiptMatchesTarget": receipt_ok,
            "cliVersionMatchesTarget": version_ok,
            "differentDaemonServesTarget": daemon_ok,
        }
        if all(checks.values()) or time.monotonic() >= deadline:
            return final_receipt, final_version, final_daemon, checks
        time.sleep(wr.POST_POLL_INTERVAL_SECONDS)


def _evaluate_cross_version_result(
    *,
    case_id: str,
    with_agent: bool,
    update_checks: dict[str, bool],
    data_report: dict[str, Any],
    extra_alive_after_update: bool | None,
    old_still_works: bool | None,
) -> dict[str, Any]:
    data_intact = data_report.get("dataIntact") is True
    all_checks = {
        **update_checks,
        "dataIntact": data_intact,
        **({"extraProcessStillRunning": extra_alive_after_update is True} if with_agent else {}),
    }
    unmet = [k for k, ok in all_checks.items() if not ok]
    if not unmet:
        return {
            "status": "PASS",
            "checks": all_checks,
            "oldStillWorks": None,
            "reason": f"{case_id}: upgraded from {BASELINE_VERSION} cleanly; data intact" + ("; extra tool python still running" if with_agent else ""),
        }
    return {
        "status": "FAIL",
        "checks": all_checks,
        "oldStillWorks": old_still_works,
        "failedStep": "cross_version_update",
        "reason": f"{case_id} failed: unmet={', '.join(unmet)}; oldStillWorks={old_still_works}",
    }


def _check_old_still_works_live(
    *, mobe_bin: Path, tool_dir: Path, cli_env: dict[str, str], files_before: dict[str, int], mobe_exe_before: bool
) -> tuple[bool, dict[str, Any]]:
    files_after = wr._inventory_tool_folder(tool_dir / "mobe")
    st_res, st_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
    v_res, v_payload = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
    up_res, up_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env, timeout=30.0)
    return _evaluate_old_still_works(
        files_before=files_before,
        files_after=files_after,
        mobe_exe_before=mobe_exe_before,
        mobe_exe_after=mobe_bin.is_file(),
        status_res=st_res,
        status_daemon=ap._extract_daemon_info(st_payload) if st_res.returncode == 0 else {},
        version_res=v_res,
        version_payload=v_payload,
        upgrade_status_res=up_res,
        upgrade_status_payload=up_payload,
    )


def _run_case(case_id: str, target: ap.TargetWheel, step_box: dict[str, str]) -> dict[str, Any]:
    is_scheduled = case_id in ("scheduled-clean", "scheduled-with-agent")
    with_agent = case_id in ("scheduled-with-agent", "manual-with-agent")
    result = wr._base_record(case_id, target)
    result["baseline"] = {"version": BASELINE_VERSION, "sha256": BASELINE_SHA256}
    result["oldStillWorks"] = None

    if target.version == BASELINE_VERSION or target.sha256 == BASELINE_SHA256:
        result.update(
            status="VOID",
            failedStep="target_check",
            reason=f"public internal target {target.version} matches baseline {BASELINE_VERSION}; no newer build published yet",
        )
        return result

    base_env = ap._clean_base_env()
    step_box["step"] = "download_baseline"
    with tempfile.TemporaryDirectory(prefix="mobe-baseline-dl-") as raw_dl_dir:
        wheel_path, dl_info = _download_baseline_wheel(Path(raw_dl_dir))
        result["baselineDownload"] = dl_info
        if wheel_path is None:
            result.update(status="VOID", failedStep="download_baseline", reason=f"could not fetch baseline wheel ({dl_info.get('code')})")
            return result

        step_box["step"] = "install_baseline"
        with _LoopbackSingleWheelServer(wheel_path, BASELINE_SHA256, track=TARGET_TRACK) as srv:
            ok_base, mobe_bin, tool_dir, result["baselineInstall"] = _install_baseline_with_public_installer(base_env, loopback_dl_base=srv.base_url)
    if not ok_base or mobe_bin is None or tool_dir is None:
        result.update(status="VOID", failedStep="install_baseline", reason="failed to install baseline 0.5.6.3+gce98c1e with public installer")
        return result

    mobe_home = ap._make_fresh_mobe_home(case_id)
    state_dir = mobe_home / "state"
    cli_env, tool_dir = wr._build_cli_env(base_env, mobe_home)

    step_box["step"] = "initial_version"
    v_res, v_before = wr._safe_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
    result["initialVersion"] = ap._project_version(v_before, v_res)
    if v_res.returncode != 0 or not isinstance(v_before, dict) or v_before.get("packageVersion") != BASELINE_VERSION:
        result.update(status="VOID", failedStep="initial_version", reason=f"installed version is not {BASELINE_VERSION}")
        return result

    step_box["step"] = "set_track"
    t_res, t_payload = wr._safe_mobe_json(mobe_bin, ["config", "set", "updateTrack", TARGET_TRACK, "--json"], env=cli_env)
    result["setTrack"] = ap._project_config_set(t_payload, t_res)
    if t_res.returncode != 0 or not isinstance(t_payload, dict) or t_payload.get("value") != TARGET_TRACK:
        result.update(status="FAIL", failedStep="set_track", exitCode=t_res.returncode, reason="mobe config set updateTrack internal failed")
        return result

    clock_state = ap.ClockShiftState()
    daemon_env = dict(cli_env)
    expected_local_date: str | None = None
    init_attempted = False
    initial_pid: Any = None
    extra_proc: subprocess.Popen[str] | None = None
    try:
        if is_scheduled:
            step_box["step"] = "clock_shift"
            py_bin = wr._tool_python_path(tool_dir)
            py_bin = py_bin if py_bin.is_file() else Path(sys.executable)
            tz_value = ap._compute_posix_tz_for_target(datetime.now(UTC))
            tz_moved, tz_probe = ap._prove_tz_works(py_bin, cli_env, tz_value)
            if tz_moved:
                daemon_env["TZ"] = tz_value
                result["clock"] = {"method": "tz_env", "tzProbe": tz_probe}
                if isinstance(tz_probe.get("targetLocal"), str):
                    expected_local_date = tz_probe["targetLocal"].split("T", 1)[0]
            else:
                clock_ok, clock_state, shift_details = ap._set_system_clock_to_1515(py_bin, cli_env)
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
        daemon_started_mono = time.monotonic()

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

        if is_scheduled:
            step_box["step"] = "upgrade_status_before"
            up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            for _ in range(2):
                sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
                if isinstance(sched, dict) and sched.get("nextRunAt"):
                    break
                time.sleep(1.0)
                up_res, up_before = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
            result["upgradeStatusBefore"] = ap._project_upgrade_status(up_before, up_res)
            next_ok, next_detail = ap._check_next_run_at(result["upgradeStatusBefore"], expected_local_date)
            if not next_ok:
                result.update(status="VOID", failedStep="upgrade_status_before", reason=next_detail)
                return result

        settings_before = wr._file_digest(mobe_home / "settings.json")
        home_data_before = _snapshot_durable_home_data(mobe_home)
        sqlite_before = wusp._count_sqlite_files(mobe_home)
        files_before = wr._inventory_tool_folder(tool_dir / "mobe")
        mobe_exe_before = mobe_bin.is_file()
        result["leftoversBefore"] = _scan_upgrade_leftovers(tool_dir)

        if with_agent:
            step_box["step"] = "spawn_extra_process"
            extra_proc = wusp._spawn_sleeper(wr._tool_python_path(tool_dir), base_env)
            time.sleep(0.5)
            result["extraProcess"] = {"pid": extra_proc.pid, "aliveBeforeUpdate": wr._is_pid_alive(extra_proc.pid)}
            if not wr._is_pid_alive(extra_proc.pid):
                result.update(status="VOID", failedStep="spawn_extra_process", reason="extra tool python process did not stay alive before update")
                return result

        if is_scheduled:
            step_box["step"] = "wait_scheduled_update"
            ap._poll_until_updated(mobe_bin, cli_env, state_dir, target, initial_pid, initial_epoch, daemon_started_mono, result)
            update_checks = dict(result.get("checks") or {})
            update_succeeded = bool(update_checks) and all(update_checks.values())
        else:
            step_box["step"] = "manual_upgrade"
            u_res, u_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=wr.UPGRADE_TIMEOUT_SECONDS)
            result["manualUpgrade"] = mp._project_manual_upgrade(u_payload, u_res)
            manual_ok = u_res.returncode == 0 and isinstance(u_payload, dict) and u_payload.get("ok") is True and u_payload.get("upgraded") is True
            final_receipt, final_version, final_daemon, post_checks = _poll_manual_post_upgrade(
                mobe_bin=mobe_bin, cli_env=cli_env, target=target, initial_pid=initial_pid, initial_epoch=initial_epoch,
            )
            result.update(finalReceipt=final_receipt, finalVersion=final_version, finalDaemon=final_daemon)
            update_checks = {"manualCommandOk": manual_ok, **post_checks}
            update_succeeded = all(update_checks.values())

        extra_alive_after: bool | None = None
        if extra_proc is not None:
            extra_alive_after = wr._is_pid_alive(extra_proc.pid)
            result["extraProcess"]["aliveAfterUpdate"] = extra_alive_after

        result["leftoversRightAfter"] = _scan_upgrade_leftovers(tool_dir)

        old_still_works: bool | None = None
        if not update_succeeded:
            step_box["step"] = "check_old_still_works"
            old_still_works, result["oldStillWorksDetail"] = _check_old_still_works_live(
                mobe_bin=mobe_bin, tool_dir=tool_dir, cli_env=cli_env, files_before=files_before, mobe_exe_before=mobe_exe_before,
            )
            result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)

        step_box["step"] = "followup_leftover_check"
        if extra_proc is not None:
            wusp._terminate_proc(extra_proc, base_env)
            result["extraProcess"]["endedBeforeFollowUp"] = wr._is_pid_alive(extra_proc.pid) is False
            extra_proc = None
        fu_res, fu_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=FOLLOWUP_UPGRADE_TIMEOUT_SECONDS)
        result["followUpManualUpgrade"] = mp._project_manual_upgrade(fu_payload, fu_res)
        result["leftoversAfterFollowUp"] = _scan_upgrade_leftovers(tool_dir)
        result["leftoversPileUp"] = result["leftoversAfterFollowUp"]["count"] > 0

        step_box["step"] = "data_integrity_check"
        wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
        data_report = wusp._evaluate_strict_data_integrity(
            mobe_home=mobe_home, before_digests=home_data_before, settings_before=settings_before, sqlite_before_count=sqlite_before,
        )
        result["dataIntegrity"] = data_report
        result["dataIntact"] = data_report.get("dataIntact")

        verdict = _evaluate_cross_version_result(
            case_id=case_id,
            with_agent=with_agent,
            update_checks=update_checks,
            data_report=data_report,
            extra_alive_after_update=extra_alive_after,
            old_still_works=old_still_works,
        )
        result.update(verdict)
        wr._recheck_target(result, target)
        return result
    finally:
        wusp._terminate_proc(extra_proc, base_env)
        if init_attempted:
            wr._safe_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
            if wr._is_pid_alive(initial_pid):
                wr._kill_pid(initial_pid, base_env)
            if result.get("status") != "PASS" and "failureDiagnostics" not in result:
                result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)
        ap._restore_system_clock(clock_state, base_env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Windows cross-version update via the newer staged updater.")
    parser.add_argument("--case", required=True, choices=("scheduled-clean", "scheduled-with-agent", "manual-with-agent"), help="Case to run.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    args = parser.parse_args(argv)
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")

    try:
        target = ap._fetch_target_wheel(ap.DEFAULT_INSTALL_BASE, TARGET_TRACK)
    except Exception as error:
        outcome = {
            "case": args.case, "platform": sys.platform, "status": "VOID",
            "failedStep": "fetch_target", "errorType": type(error).__name__,
            "reason": f"failed to read target SHA256SUMS ({type(error).__name__})", "times": {"caseStartedAt": ap._utc_now_iso()},
        }
        ap._append_result(results_path, outcome)
        ap._write_summary([outcome])
        return 1

    step_box = {"step": "setup"}
    try:
        outcome = _run_case(args.case, target, step_box)
    except Exception as error:
        outcome = {
            "case": args.case, "platform": sys.platform, "status": "FAIL",
            "failedStep": step_box["step"], "errorType": type(error).__name__,
            "oldStillWorks": None,
            "reason": f"unexpected {type(error).__name__} at step {step_box['step']}", "times": {"caseStartedAt": ap._utc_now_iso()},
        }
    ap._append_result(results_path, outcome)
    ap._write_summary([outcome])
    return 0 if outcome.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
