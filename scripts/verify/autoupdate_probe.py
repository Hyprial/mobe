#!/usr/bin/env python3
# Probe: real automatic update from public 0.5.6.2 on Linux and Windows.
# - Installs 0.5.6.2 from https://dl.hyprial.com using the installer from the
#   v0.5.6.2 tag in this checkout, then verifies whether the daemon's own
#   scheduled 15:17 auto-update downloads the target wheel, updates the receipt
#   and CLI version, restarts onto a different daemon process serving the
#   target version, and records ok: true in autoupdate-last.json.
# - Never invokes `mobe daemon upgrade`, `upgrade run`, `upgrade apply`,
#   `trigger()`, or `mobe config set autoUpgrade`: the default-on script
#   install behavior and the daemon's own calendar scheduler are under test.
# - File-only observation while updating: from daemon start until
#   autoupdate-last.json is written by this run, observes only files on disk so
#   running `mobe` cannot lock files being replaced on Windows. Once
#   autoupdate-last.json appears, polls `mobe` at most once every 10 seconds.
# - Checks `nextRunAt` right after start (must be 15:17 of the same local day,
#   else VOID) and re-reads SHA256SUMS at the end (if the target moved and the
#   case did not already pass on the recorded target, VOID with both versions).
# - Second target: set CANDIDATE_DL_BASE (loopback http:// URL) or
#   CANDIDATE_WHEEL_DIR (directory containing a candidate stable wheel, served
#   over loopback HTTP) at the top of this file or via CLI flags to repeat the
#   probe against a final release candidate on the stable track.
# - Public output discipline: never prints environment variables, raw stdout or
#   stderr, local paths, or raw/redacted log files; records only named fields
#   and allow-listed event summaries on failure.
"""End-to-end probe verifying 0.5.6.2 scheduled auto-update on Linux and Windows."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlsplit
import urllib.request

DEFAULT_INSTALL_BASE = "https://dl.hyprial.com"
DEFAULT_TARGET_TRACK = "internal"
CANDIDATE_DL_BASE: str | None = None
CANDIDATE_WHEEL_DIR: str | None = None

BASELINE_TAG = "v0.5.6.2"
BASELINE_VERSION = "0.5.6.2"
WAIT_TIMEOUT_SECONDS = 12 * 60.0
FILE_POLL_INTERVAL_SECONDS = 3.0
CLI_POLL_INTERVAL_SECONDS = 10.0
RECONCILE_GRACE_SECONDS = 15.0
MANIFEST_TIMEOUT_SECONDS = 120.0
INSTALL_TIMEOUT_SECONDS = 600.0
COMMAND_TIMEOUT_SECONDS = 120.0
TARGET_LOCAL_HOUR = 15
TARGET_LOCAL_MINUTE = 15
MAX_DAEMON_EVENTS = 200
MAX_FREE_TEXT_CHARS = 200
TIMEOUT_EXIT_CODE = 124

_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")
_SYSTEMD_PROBE_VARS = ("TZ", "MOBE_NETWORK_ISOLATED", "MOBE_USAGE_DISABLE", "MOBE_OWNER", "MOBE_DL_BASE")
_DIGEST_RE = re.compile(r"[0-9a-fA-F]{64}")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_URL_RE = re.compile(r"\b(?:https?|wss?|file)://[^\s<>\"'`]+", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|\\\\)[^\s\"'`,;()<>]+")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:[A-Za-z0-9._~@+-]+/)+[A-Za-z0-9._~@+-]*")
_DAEMON_EVENT_FIELDS = ("ts", "level", "event", "trigger", "reason", "exitCode", "errorType", "code", "version")
_AUTOUPDATE_LOG_FIELDS = ("ok", "code", "track", "resolvedVersion", "upgraded", "restartRequired")
_DAEMON_EVENT_KEYWORDS = ("start", "stop", "restart", "error", "fail")


@dataclass(frozen=True)
class TargetWheel:
    """Resolved wheel entry from a track SHA256SUMS manifest."""

    track: str
    dl_base: str
    version: str
    name: str
    sha256: str


@dataclass(frozen=True)
class CmdResult:
    """Bounded subprocess outcome that never lets TimeoutExpired escape."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


@dataclass
class ClockShiftState:
    """Tracks whether the runner's system clock was shifted and needs restoration."""

    shifted: bool = False
    before_utc: datetime | None = None
    shifted_at_monotonic: float = 0.0


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_base_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _PROXY_VARS}
    env["NO_COLOR"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def _sanitize_free_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(_POSIX_PATH_RE.sub("<path>", _WIN_PATH_RE.sub("<path>", _URL_RE.sub("<url>", value))).split())
    return cleaned[:MAX_FREE_TEXT_CHARS] if cleaned else None


def _pick_scalars(source: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: source[k] for k in keys if k in source and (source[k] is None or isinstance(source[k], (bool, int, float, str)))} if isinstance(source, dict) else {}


def _project_or_rc(payload: dict[str, Any] | None, res: CmdResult, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    out = _pick_scalars(payload, keys)
    if (err := _sanitize_free_text(payload.get("error"))) is not None:
        out["error"] = err
    return out


def _project_version(payload: dict[str, Any] | None, res: CmdResult) -> dict[str, Any]:
    return _project_or_rc(payload, res, ("ok", "packageVersion", "localVersion", "installKind", "track", "code"))


def _project_config_set(payload: dict[str, Any] | None, res: CmdResult) -> dict[str, Any]:
    return _project_or_rc(payload, res, ("ok", "key", "value", "code"))


def _project_init(payload: dict[str, Any] | None, res: CmdResult) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    source = payload["daemon"] if isinstance(payload.get("daemon"), dict) else payload
    out = {**_project_or_rc(payload, res, ("ok", "code")), **_pick_scalars(source, ("running", "pid", "epoch", "version", "phase"))}
    if isinstance(payload.get("service"), dict):
        out["service"] = _pick_scalars(payload["service"], ("ok", "skipped", "platform", "installed", "loaded", "running", "supervision", "reason"))
        if (detail := _sanitize_free_text(payload["service"].get("detail"))) is not None:
            out["service"]["detail"] = detail
    return out


def _project_service_status(payload: dict[str, Any] | None, res: CmdResult) -> dict[str, Any]:
    return _project_or_rc(payload, res, ("ok", "platform", "installed", "loaded", "running", "supervision", "bootPersistent", "templateMatches", "code", "reason"))


def _project_upgrade_status(payload: dict[str, Any] | None, res: CmdResult) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    out = _pick_scalars(payload, ("ok", "autoUpgradeEnabled", "installKind", "track", "currentVersion", "availableVersion", "availableWheel", "availableDecision", "skipReason", "restartRequired", "pendingRestartState", "code"))
    if (avail_err := _sanitize_free_text(payload.get("availableError"))) is not None:
        out["availableError"] = avail_err
    if isinstance(payload.get("scheduler"), dict):
        out["scheduler"] = _pick_scalars(payload["scheduler"], ("running", "active", "pending", "nextRunAt", "lastTrigger", "lastExitCode", "autoUpgradeEnabled", "lastSkipReason"))
    return out


def _project_receipt(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    inst = payload.get("install") if isinstance(payload, dict) else None
    if not isinstance(inst, dict):
        return None
    method = inst.get("method")
    return {"version": inst.get("installed_version"), "sha256": inst.get("wheel_sha256"), "track": inst.get("track"), "installKind": "script" if payload.get("schema") == 1 and method == "wheel" else method}


def _project_last_run(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    out = _pick_scalars(payload, ("ok", "at", "track", "resolvedVersion", "resolvedSha256", "wheelInstalled", "upgraded", "restartRequired", "skipped", "code", "declinedDowngrade"))
    if (err := _sanitize_free_text(payload.get("error"))) is not None:
        out["error"] = err
    if isinstance(payload.get("autoRestart"), dict):
        auto = payload["autoRestart"]
        out["autoRestart"] = {**_pick_scalars(auto, ("scheduled", "via")), "reason": _sanitize_free_text(auto.get("reason")),
                              "busyCount": len(auto["busy"]) if isinstance(auto.get("busy"), list) else None}
    if isinstance(payload.get("restart"), dict):
        r = _pick_scalars(payload["restart"], ("restarted", "awaitingConfirmation"))
        if isinstance(payload["restart"].get("after"), dict):
            r["after"] = _pick_scalars(payload["restart"]["after"], ("running", "pid", "epoch", "version"))
        out["restart"] = r
    if isinstance(payload.get("restartConfirmation"), dict):
        out["restartConfirmation"] = _pick_scalars(payload["restartConfirmation"], ("newPid", "newEpoch", "restartedAt"))
    return out


def _is_kept_daemon_event(entry: dict[str, Any]) -> bool:
    event = entry.get("event")
    if isinstance(event, str) and (event.lower().startswith("autoupdate.") or any(tok in event.lower() for tok in _DAEMON_EVENT_KEYWORDS)):
        return True
    return entry.get("level") in ("error", "critical")


def _project_daemon_event(entry: dict[str, Any]) -> dict[str, Any]:
    out = _pick_scalars(entry, _DAEMON_EVENT_FIELDS)
    if "reason" in out:
        if (sanitized := _sanitize_free_text(out["reason"])) is None:
            del out["reason"]
        else:
            out["reason"] = sanitized
    return out


def _platform_pattern() -> str:
    system, machine = platform.system(), platform.machine()
    if system == "Linux" and machine in ("x86_64", "aarch64"):
        return f"manylinux_[0-9]+_[0-9]+_{machine}([.]manylinux[0-9]+_{machine})?"
    if system == "Windows" and machine.upper() == "AMD64":
        return "win_amd64"
    raise RuntimeError(f"unsupported platform for probe: {system}/{machine}")


def _wheel_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(r"mobe-[0-9][A-Za-z0-9.!+_]*-(py3-none|cp312-abi3)-" + pattern + r"\.whl")


def _select_wheel(manifest: str, pattern: str) -> list[tuple[str, str]]:
    accepted = _wheel_regex(pattern)
    matches: list[tuple[str, str]] = []
    for raw in manifest.split("\n"):
        fields = raw.removesuffix("\r").split()
        if len(fields) == 2 and _DIGEST_RE.fullmatch(fields[0]) and accepted.fullmatch(fields[1].removeprefix("*")):
            matches.append((fields[0].lower(), fields[1].removeprefix("*")))
    return matches


def _validate_loopback_base(url: str) -> str:
    cleaned = url.strip()
    parts = urlsplit(cleaned)
    if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS or parts.username is not None or parts.password is not None:
        raise ValueError(f"candidate MOBE_DL_BASE must be a credential-free loopback http:// URL; got {url!r}")
    return cleaned.rstrip("/")


def _fetch_target_wheel(dl_base: str, track: str) -> TargetWheel:
    url = f"{dl_base.rstrip('/')}/wheel/{track}/SHA256SUMS"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mobe-autoupdate-probe"}), timeout=MANIFEST_TIMEOUT_SECONDS) as resp:
        text = resp.read().decode("utf-8")
    pattern = _platform_pattern()
    matches = _select_wheel(text, pattern)
    if len(matches) != 1:
        raise RuntimeError(f"expected exactly 1 wheel for {pattern} in track {track}; found {len(matches)}")
    sha256, name = matches[0]
    return TargetWheel(track=track, dl_base=dl_base.rstrip("/"), version=name.removeprefix("mobe-").split("-", 1)[0], name=name, sha256=sha256)


class _QuietHandler(SimpleHTTPRequestHandler):
    """Static handler for loopback candidate wheels without stderr spam."""

    def log_message(self, format: str, *args: Any) -> None:
        return


class _LoopbackWheelServer:
    """Serve a single candidate stable wheel directory on 127.0.0.1."""

    def __init__(self, wheel_dir: Path) -> None:
        self._wheel_dir = wheel_dir
        self._stage: tempfile.TemporaryDirectory[str] | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def __enter__(self) -> _LoopbackWheelServer:
        accepted = _wheel_regex(_platform_pattern())
        candidates = sorted(p for p in self._wheel_dir.iterdir() if p.is_file() and accepted.fullmatch(p.name))
        if len(candidates) != 1:
            raise RuntimeError(f"expected exactly 1 matching wheel in candidate directory; found {len(candidates)}")
        wheel = candidates[0]
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest().lower()
        self._stage = tempfile.TemporaryDirectory(prefix="mobe-candidate-srv-")
        stable_dir = Path(self._stage.name) / "wheel" / "stable"
        stable_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wheel, stable_dir / wheel.name)
        (stable_dir / "SHA256SUMS").write_text(f"{digest}  {wheel.name}\n", encoding="utf-8")
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_QuietHandler, directory=self._stage.name))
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


def _run_cmd(argv: list[str], *, env: dict[str, str], cwd: Path | None = None, timeout: float = COMMAND_TIMEOUT_SECONDS) -> CmdResult:
    try:
        completed = subprocess.run(argv, cwd=str(cwd) if cwd is not None else None, env=env, text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return CmdResult(returncode=TIMEOUT_EXIT_CODE, stdout=out, stderr=err, timed_out=True)
    return CmdResult(returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr, timed_out=False)


def _parse_last_json_object(text: str) -> dict[str, Any] | None:
    for candidate in (text.strip(), *(line.strip() for line in reversed(text.splitlines()))):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _run_mobe_json(mobe_bin: Path, args: list[str], *, env: dict[str, str], timeout: float = COMMAND_TIMEOUT_SECONDS) -> tuple[CmdResult, dict[str, Any] | None]:
    res = _run_cmd([str(mobe_bin), *args], env=env, timeout=timeout)
    return res, _parse_last_json_object(res.stdout)


def _receipt_path(env: dict[str, str]) -> Path:
    return Path(env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")) / "mobe" / "install.json"


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _resolve_uv_paths(env: dict[str, str]) -> tuple[Path, Path, Path]:
    uv = shutil.which("uv", path=env.get("PATH"))
    if not uv:
        raise RuntimeError("uv was not found on PATH")
    bin_res = _run_cmd([uv, "tool", "dir", "--bin"], env=env, timeout=30.0)
    tool_res = _run_cmd([uv, "tool", "dir"], env=env, timeout=30.0)
    if bin_res.returncode != 0 or not bin_res.stdout.strip():
        raise RuntimeError(f"uv tool dir --bin failed (rc={bin_res.returncode})")
    if tool_res.returncode != 0 or not tool_res.stdout.strip():
        raise RuntimeError(f"uv tool dir failed (rc={tool_res.returncode})")
    return Path(uv), Path(bin_res.stdout.strip().splitlines()[0]), Path(tool_res.stdout.strip().splitlines()[0])


def _prepend_path(env: dict[str, str], directories: list[Path]) -> dict[str, str]:
    updated = dict(env)
    parts = [str(item) for item in directories] + ([updated["PATH"]] if updated.get("PATH") else [])
    updated["PATH"] = os.pathsep.join(dict.fromkeys(parts))
    return updated


def _extract_tag_installer(repo_root: Path, dest_dir: Path) -> Path:
    installer_name = "install.ps1" if sys.platform == "win32" else "install.sh"
    res = _run_cmd(["git", "show", f"{BASELINE_TAG}:{installer_name}"], env=_clean_base_env(), cwd=repo_root, timeout=30.0)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"could not read {BASELINE_TAG}:{installer_name} (rc={res.returncode})")
    path = dest_dir / installer_name
    path.write_text(res.stdout, encoding="utf-8", newline="\n")
    return path


def _strip_uv_from_path(env: dict[str, str]) -> dict[str, str]:
    updated = {k: v for k, v in env.items() if k != "UV_INSTALL_DIR"}
    parts = [p for p in updated.get("PATH", "").split(os.pathsep) if p and not (Path(p) / "uv").exists()]
    updated["PATH"] = os.pathsep.join(parts)
    return updated


def _install_baseline_0562(repo_root: Path, base_env: dict[str, str], *, hide_uv: bool = False) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    _receipt_path(base_env).unlink(missing_ok=True)
    if existing_uv := shutil.which("uv", path=base_env.get("PATH")):
        _run_cmd([existing_uv, "tool", "uninstall", "mobe"], env=base_env, timeout=60.0)
    if hide_uv:
        (Path.home() / ".local" / "bin" / "uv").unlink(missing_ok=True)
        install_env = {**_strip_uv_from_path(base_env), "MOBE_TRACK": "stable", "MOBE_DL_BASE": DEFAULT_INSTALL_BASE}
    else:
        uv_path, tool_bin_dir, _ = _resolve_uv_paths(base_env)
        install_env = {**_prepend_path(base_env, [tool_bin_dir, uv_path.parent]), "MOBE_TRACK": "stable", "MOBE_DL_BASE": DEFAULT_INSTALL_BASE}

    with tempfile.TemporaryDirectory(prefix="mobe-installer-0562-") as raw_tmp:
        installer = _extract_tag_installer(repo_root, Path(raw_tmp))
        if sys.platform == "win32":
            install_env = {k: v for k, v in install_env.items() if k.upper() != "PSMODULEPATH"}
            shell = shutil.which("powershell") or shutil.which("pwsh")
            if not shell:
                return False, None, None, {"ok": False, "returncode": 127, "code": "powershell_missing"}
            argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer)]
        else:
            argv = ["sh", str(installer)]
        completed = _run_cmd(argv, env=install_env, timeout=INSTALL_TIMEOUT_SECONDS)

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode, "timedOut": completed.timed_out, "uvBootstrapped": hide_uv}
    if completed.returncode != 0:
        info["error"] = _sanitize_free_text(completed.stderr.rpartition("mobe install:")[2])
        return False, None, None, info
    post_env = _prepend_path(_strip_uv_from_path(base_env), [Path.home() / ".local" / "bin"]) if hide_uv else base_env
    if hide_uv and not (Path.home() / ".local" / "bin" / "uv").is_file():
        info.update(ok=False, code="local_bin_uv_missing")
        return False, None, None, info
    _, tool_bin_dir, tool_dir = _resolve_uv_paths(post_env)
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    if not mobe_bin.is_file():
        found = shutil.which("mobe", path=post_env.get("PATH"))
        if not found:
            info.update(ok=False, code="mobe_executable_missing")
            return False, None, None, info
        mobe_bin = Path(found)
    tool_python = tool_dir / "mobe" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return True, mobe_bin, tool_python if tool_python.is_file() else Path(sys.executable), info


def _compute_posix_tz_for_target(now_utc: datetime) -> str:
    now_minutes = now_utc.hour * 60 + now_utc.minute + (1 if now_utc.second >= 30 else 0)
    diff_minutes = (TARGET_LOCAL_HOUR * 60 + TARGET_LOCAL_MINUTE) - now_minutes
    while diff_minutes > 12 * 60:
        diff_minutes -= 24 * 60
    while diff_minutes <= -12 * 60:
        diff_minutes += 24 * 60
    posix_offset = -diff_minutes
    sign = "+" if posix_offset >= 0 else "-"
    magnitude = abs(posix_offset)
    return f"UTC{sign}{magnitude // 60:02d}:{magnitude % 60:02d}"


def _probe_python_local_time(python_bin: Path, env: dict[str, str], tz_value: str | None) -> dict[str, Any]:
    probe_env = {**env, "TZ": tz_value} if tz_value is not None else {k: v for k, v in env.items() if k != "TZ"}
    code = (
        "import datetime, json; local = datetime.datetime.now(); utc = datetime.datetime.now(datetime.timezone.utc); "
        "print(json.dumps({'local': local.isoformat(timespec='seconds'), 'utc': utc.isoformat(timespec='seconds'), "
        "'hour': local.hour, 'minute': local.minute, 'second': local.second, "
        "'offsetSeconds': round((local - utc.replace(tzinfo=None)).total_seconds())}))"
    )
    res = _run_cmd([str(python_bin), "-c", code], env=probe_env, timeout=30.0)
    parsed = _parse_last_json_object(res.stdout) if res.returncode == 0 else None
    if parsed is None:
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    return {**_pick_scalars(parsed, ("local", "utc", "hour", "minute", "second", "offsetSeconds")), "ok": True}


def _is_near_1515(probe: dict[str, Any]) -> bool:
    hour, minute = probe.get("hour"), probe.get("minute")
    return bool(probe.get("ok")) and isinstance(hour, int) and isinstance(minute, int) and (TARGET_LOCAL_HOUR * 60 + 13) <= (hour * 60 + minute) <= (TARGET_LOCAL_HOUR * 60 + 16)


def _prove_tz_works(python_bin: Path, env: dict[str, str], tz_value: str) -> tuple[bool, dict[str, Any]]:
    ctrl_west = _probe_python_local_time(python_bin, env, "UTC+05:00")
    ctrl_east = _probe_python_local_time(python_bin, env, "UTC-05:00")
    target = _probe_python_local_time(python_bin, env, tz_value)
    diff_hours: float | None = None
    if ctrl_west.get("ok") and ctrl_east.get("ok"):
        w_off, e_off = ctrl_west.get("offsetSeconds"), ctrl_east.get("offsetSeconds")
        if isinstance(w_off, (int, float)) and isinstance(e_off, (int, float)):
            diff_hours = round((e_off - w_off) / 3600.0, 2)
    moved = diff_hours is not None and abs(diff_hours - 10.0) < 0.2 and _is_near_1515(target)
    return moved, {"tzValue": tz_value, "moved": moved, "controlDiffHours": diff_hours, "targetLocal": target.get("local"), "targetUtc": target.get("utc")}


def _nearest_1515_local(now_local: datetime) -> datetime:
    candidates = [(now_local + timedelta(days=d)).replace(hour=TARGET_LOCAL_HOUR, minute=TARGET_LOCAL_MINUTE, second=0, microsecond=0) for d in (-1, 0, 1)]
    return min(candidates, key=lambda item: abs((item - now_local).total_seconds()))


def _set_system_clock_to_1515(python_bin: Path, env: dict[str, str]) -> tuple[bool, ClockShiftState, dict[str, Any]]:
    before_utc, now_local = datetime.now(UTC), datetime.now()
    target_local = _nearest_1515_local(now_local)
    target_str = target_local.strftime("%Y-%m-%dT%H:%M:%S")
    details: dict[str, Any] = {
        "beforeUtc": before_utc.isoformat(timespec="seconds").replace("+00:00", "Z"), "beforeLocal": now_local.isoformat(timespec="seconds"),
        "targetLocal": target_str, "deltaSeconds": round((target_local - now_local).total_seconds(), 2),
    }
    if sys.platform == "win32":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            details["code"] = "powershell_missing"
            return False, ClockShiftState(), details
        cmd = (
            "Stop-Service w32time -ErrorAction SilentlyContinue; "
            f"$t = [DateTime]::ParseExact('{target_str}', 'yyyy-MM-ddTHH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture); "
            "Set-Date -Date $t | Out-Null"
        )
        res = _run_cmd([shell, "-NoProfile", "-Command", cmd], env=env, timeout=30.0)
    else:
        res = _run_cmd(["sudo", "-n", "date", "-s", target_str], env=env, timeout=30.0)
    details.update(returncode=res.returncode, timedOut=res.timed_out)
    if res.returncode != 0:
        return False, ClockShiftState(), details
    state = ClockShiftState(shifted=True, before_utc=before_utc, shifted_at_monotonic=time.monotonic())
    after_probe = _probe_python_local_time(python_bin, env, None)
    details.update(afterLocal=after_probe.get("local"), afterUtc=after_probe.get("utc"))
    if not _is_near_1515(after_probe):
        details["code"] = "clock_did_not_move_near_1515"
        return False, state, details
    return True, state, details


def _restore_system_clock(state: ClockShiftState, env: dict[str, str]) -> None:
    if not state.shifted or state.before_utc is None:
        return
    utc_str = (state.before_utc + timedelta(seconds=max(0.0, time.monotonic() - state.shifted_at_monotonic))).strftime("%Y-%m-%dT%H:%M:%SZ")
    if sys.platform == "win32":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if shell:
            cmd = (
                f"$u = [DateTime]::ParseExact('{utc_str}', 'yyyy-MM-ddTHH:mm:ssZ', [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AdjustToUniversal); "
                "Set-Date -Date $u.ToLocalTime() | Out-Null; Start-Service w32time -ErrorAction SilentlyContinue"
            )
            _run_cmd([shell, "-NoProfile", "-Command", cmd], env=env, timeout=30.0)
    else:
        _run_cmd(["sudo", "-n", "date", "-u", "-s", utc_str], env=env, timeout=30.0)
    state.shifted = False


def _check_next_run_at(upgrade_status: dict[str, Any] | None, expected_local_date: str | None) -> tuple[bool, str]:
    scheduler = upgrade_status.get("scheduler") if isinstance(upgrade_status, dict) else None
    next_run = scheduler.get("nextRunAt") if isinstance(scheduler, dict) else None
    if not isinstance(next_run, str) or not next_run:
        return False, "scheduler.nextRunAt missing after daemon start"
    try:
        parsed = datetime.fromisoformat(next_run)
    except ValueError:
        return False, f"scheduler.nextRunAt unparseable: {next_run}"
    if expected_local_date and parsed.date().isoformat() != expected_local_date:
        return False, f"scheduler.nextRunAt {next_run} is not on expected local day {expected_local_date}"
    if parsed.hour != TARGET_LOCAL_HOUR or parsed.minute != 17 or parsed.second != 0:
        return False, f"scheduler.nextRunAt {next_run} is not 15:17"
    return True, next_run


def _systemd_bus_env(base_env: dict[str, str]) -> dict[str, str]:
    env = dict(base_env)
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        return env
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{getuid()}"
    bus_path = Path(runtime_dir) / "bus"
    if bus_path.exists():
        env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus_path}")
    return env


def _probe_systemd_user_manager(base_env: dict[str, str]) -> tuple[bool, dict[str, Any]]:
    systemctl = shutil.which("systemctl", path=base_env.get("PATH"))
    if not systemctl:
        return False, {"available": False, "code": "systemctl_not_found"}
    env = _systemd_bus_env(base_env)
    show = _run_cmd([systemctl, "--user", "show-environment"], env=env, timeout=15.0)
    if show.returncode != 0:
        return False, {"available": False, "code": "user_manager_unreachable", "returncode": show.returncode, "timedOut": show.timed_out}
    running = _run_cmd([systemctl, "--user", "is-system-running"], env=env, timeout=15.0)
    return True, {"available": True, "state": (running.stdout.strip().splitlines() or ["unknown"])[0]}


def _set_systemd_user_env(env: dict[str, str], values: dict[str, str]) -> tuple[bool, int]:
    systemctl = shutil.which("systemctl", path=env.get("PATH"))
    if not systemctl:
        return False, 127
    res = _run_cmd([systemctl, "--user", "set-environment", *(f"{k}={v}" for k, v in values.items())], env=env, timeout=15.0)
    return res.returncode == 0, res.returncode


def _unset_systemd_user_env(env: dict[str, str]) -> None:
    systemctl = shutil.which("systemctl", path=env.get("PATH"))
    if systemctl:
        _run_cmd([systemctl, "--user", "unset-environment", *_SYSTEMD_PROBE_VARS], env=env, timeout=15.0)


def _find_scheduler_events(state_dir: Path) -> dict[str, Any]:
    logs_dir = state_dir / "logs"
    candidates = sorted(p for p in logs_dir.rglob("daemon.jsonl*") if p.is_file()) if logs_dir.is_dir() else []
    out: dict[str, Any] = {"startedSchedule": None, "completed": [], "skipped": [], "failed": []}
    bucket_map = {"autoupdate.run.completed": "completed", "autoupdate.run.skipped": "skipped", "autoupdate.run.failed": "failed"}
    for path in candidates:
        for entry in _iter_jsonl_dicts(path):
            ev = entry.get("event")
            if ev == "autoupdate.run.started" and entry.get("trigger") == "schedule" and out["startedSchedule"] is None:
                out["startedSchedule"] = _project_daemon_event(entry)
            elif ev in bucket_map:
                out[bucket_map[ev]].append(_project_daemon_event(entry))
    return out


def _iter_jsonl_dicts(src: Path) -> list[dict[str, Any]]:
    if not src.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for raw in src.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                entries.append(parsed)
    return entries


def _extract_daemon_summary(src: Path) -> list[dict[str, Any]]:
    return [p for e in _iter_jsonl_dicts(src) if _is_kept_daemon_event(e) and (p := _project_daemon_event(e))][-MAX_DAEMON_EVENTS:]


def _extract_autoupdate_log_summary(src: Path) -> list[dict[str, Any]]:
    return [p for e in _iter_jsonl_dicts(src) if (p := _pick_scalars(e, _AUTOUPDATE_LOG_FIELDS))]


def _collect_failure_diagnostics(state_dir: Path) -> dict[str, Any]:
    return {"daemonEvents": _extract_daemon_summary(state_dir / "logs" / "daemon.jsonl"), "autoupdateLogEntries": _extract_autoupdate_log_summary(state_dir / "autoupdate.log")}


def _make_fresh_mobe_home(case_id: str) -> Path:
    return (Path.home().resolve() / f".mp-sys-{secrets.token_hex(3)}") if "systemd" in case_id else (Path(tempfile.gettempdir()).resolve() / f"mp-uns-{secrets.token_hex(3)}")


def _extract_daemon_info(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    return _pick_scalars(payload["daemon"] if isinstance(payload.get("daemon"), dict) else payload, ("running", "pid", "epoch", "version", "phase"))


def _poll_until_updated(
    mobe_bin: Path, cli_env: dict[str, str], state_dir: Path, target: TargetWheel,
    initial_pid: Any, initial_epoch: Any, daemon_started_mono: float, result: dict[str, Any],
) -> None:
    deadline = daemon_started_mono + WAIT_TIMEOUT_SECONDS
    receipt_file, last_run_file = _receipt_path(cli_env), state_dir / "autoupdate-last.json"
    seen: dict[str, float | None] = dict.fromkeys(("scheduler", "receipt", "version", "daemon", "last_ok", "all_met", "failure"))
    last_cli_poll_mono: float | None = None
    final_version: dict[str, Any] | None = None
    final_receipt: dict[str, Any] | None = None
    final_daemon: dict[str, Any] = {}
    final_last_run: dict[str, Any] | None = None
    events_snapshot: dict[str, Any] = {}

    def _mark(key: str, at_field: str, elapsed_field: str, now_mono: float, elapsed: float, ts: Any = None) -> None:
        if seen[key] is None:
            seen[key] = now_mono
            result["times"][at_field] = _utc_now_iso() if ts is None else ts
            result["times"][elapsed_field] = elapsed

    while time.monotonic() < deadline:
        now_mono = time.monotonic()
        elapsed = round(now_mono - daemon_started_mono, 2)

        events_snapshot = _find_scheduler_events(state_dir)
        started_ev = events_snapshot["startedSchedule"]
        scheduler_ok = started_ev is not None
        if scheduler_ok:
            _mark("scheduler", "schedulerStartedAt", "schedulerSeenElapsedSec", now_mono, elapsed, started_ev.get("ts"))

        final_receipt = _project_receipt(_read_json_file(receipt_file))
        receipt_ok = isinstance(final_receipt, dict) and final_receipt.get("version") == target.version and final_receipt.get("sha256") == target.sha256
        if receipt_ok:
            _mark("receipt", "receiptUpdatedAt", "receiptUpdatedElapsedSec", now_mono, elapsed)

        final_last_run = _project_last_run(_read_json_file(last_run_file))
        last_written = isinstance(final_last_run, dict)
        last_ok = last_written and final_last_run.get("ok") is True and final_last_run.get("skipped") is not True
        if last_ok:
            _mark("last_ok", "lastRunOkAt", "lastRunOkElapsedSec", now_mono, elapsed)

        if last_written and last_ok and (last_cli_poll_mono is None or (now_mono - last_cli_poll_mono) >= CLI_POLL_INTERVAL_SECONDS):
            last_cli_poll_mono = now_mono
            v_res, v_payload = _run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            if v_res.returncode == 0 and isinstance(v_payload, dict):
                final_version = _project_version(v_payload, v_res)
            d_res, d_payload = _run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
            if d_res.returncode == 0 and isinstance(d_payload, dict):
                final_daemon = _extract_daemon_info(d_payload)

        version_ok = isinstance(final_version, dict) and final_version.get("packageVersion") == target.version
        if version_ok:
            _mark("version", "versionUpdatedAt", "versionUpdatedElapsedSec", now_mono, elapsed)

        new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
        different_process = isinstance(new_pid, int) and new_pid > 0 and new_pid != initial_pid and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
        daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target.version and different_process
        if daemon_ok:
            _mark("daemon", "daemonRestartedAt", "daemonRestartedElapsedSec", now_mono, elapsed)

        result["checks"] = {
            "schedulerStartedWithSchedule": scheduler_ok, "receiptMatchesTarget": receipt_ok,
            "cliVersionMatchesTarget": version_ok, "differentDaemonServesTarget": daemon_ok, "autoupdateLastOk": last_ok,
        }
        if scheduler_ok and receipt_ok and version_ok and daemon_ok and last_ok:
            seen["all_met"] = seen["all_met"] or now_mono
            settled = isinstance(final_last_run, dict) and final_last_run.get("restartRequired") is not True
            if settled or (now_mono - seen["all_met"]) >= RECONCILE_GRACE_SECONDS:
                result["status"] = "PASS"
                result["reason"] = f"scheduled auto-update upgraded {BASELINE_VERSION} -> {target.version} and restarted daemon pid {initial_pid} -> {new_pid}"
                break

        run_failed = (isinstance(final_last_run, dict) and final_last_run.get("ok") is False) or bool(events_snapshot["skipped"]) or bool(events_snapshot["failed"])
        if run_failed:
            seen["failure"] = seen["failure"] or now_mono
            if (now_mono - seen["failure"]) >= RECONCILE_GRACE_SECONDS:
                result.update(status="FAIL", failedStep="scheduled_run", reason="scheduled auto-update run failed or was skipped")
                break
        time.sleep(FILE_POLL_INTERVAL_SECONDS)

    result["times"]["elapsedSeconds"] = round(time.monotonic() - daemon_started_mono, 2)
    result.update(finalVersion=final_version, finalReceipt=final_receipt, finalDaemon=final_daemon, autoupdateLast=final_last_run, schedulerEvents=events_snapshot)


def _run_case(
    *, case_id: str, use_systemd: bool, repo_root: Path, target: TargetWheel, candidate_mode: bool, step_box: dict[str, str]
) -> dict[str, Any]:
    step_box["step"] = "setup"
    result: dict[str, Any] = {
        "case": case_id, "platform": sys.platform, "arch": platform.machine(), "status": "FAIL", "reason": "",
        "target": {"track": target.track, "source": "loopback" if candidate_mode else "public", "version": target.version, "wheel": target.name, "sha256": target.sha256},
        "times": {"caseStartedAt": _utc_now_iso()},
        "checks": dict.fromkeys(("schedulerStartedWithSchedule", "receiptMatchesTarget", "cliVersionMatchesTarget", "differentDaemonServesTarget", "autoupdateLastOk"), False),
    }

    def _stop(status: str, reason: str, *, step: str | None = None, exit_code: int | None = None, error_code: Any = None) -> dict[str, Any]:
        result.update(status=status, reason=reason, **({"failedStep": step} if step is not None else {}), **({"exitCode": exit_code} if exit_code is not None else {}), **({"errorCode": error_code} if isinstance(error_code, str) and error_code else {}))
        return result

    base_env = _clean_base_env()
    if use_systemd:
        step_box["step"] = "systemd_probe"
        base_env = _systemd_bus_env(base_env)
        available, result["systemdProbe"] = _probe_systemd_user_manager(base_env)
        if not available:
            return _stop("BLOCKED", "systemd user manager unavailable on hosted runner", step="systemd_probe")

    if target.version == BASELINE_VERSION and not candidate_mode:
        return _stop("VOID", f"target track {target.track!r} offers {target.version}, same as baseline {BASELINE_VERSION}", step="target_check")

    hide_uv = case_id == "linux-systemd"
    step_box["step"] = "install_baseline"
    install_ok, mobe_bin, tool_python, result["baselineInstall"] = _install_baseline_0562(repo_root, base_env, hide_uv=hide_uv)
    if not install_ok or mobe_bin is None or tool_python is None:
        return _stop("VOID", "failed to install 0.5.6.2 with v0.5.6.2 installer", step="install_baseline", exit_code=result["baselineInstall"].get("returncode"), error_code=result["baselineInstall"].get("code"))

    work_env = _prepend_path(_strip_uv_from_path(base_env), [Path.home() / ".local" / "bin"]) if hide_uv else base_env
    uv_path, tool_bin_dir, _ = _resolve_uv_paths(work_env)
    mobe_home = _make_fresh_mobe_home(case_id)
    state_dir = mobe_home / "state"
    cli_env = _prepend_path(work_env, [tool_bin_dir, uv_path.parent])
    cli_env.update({"MOBE_HOME": str(mobe_home), "MOBE_NETWORK_ISOLATED": "1", "MOBE_USAGE_DISABLE": "1", "MOBE_OWNER": "probe"})
    cli_env.pop("MOBE_SERVICE_AUTOINSTALL", None) if use_systemd else cli_env.__setitem__("MOBE_SERVICE_AUTOINSTALL", "0")
    cli_env.pop("HARNESS_STATE_DIR", None)
    cli_env.pop("HARNESS_SOCKET_PATH", None)

    step_box["step"] = "initial_version"
    v_res, version_before = _run_mobe_json(mobe_bin, ["version", "--json"], env={**cli_env, "MOBE_DL_BASE": DEFAULT_INSTALL_BASE})
    result["initialVersion"] = _project_version(version_before, v_res)
    if v_res.returncode != 0 or not isinstance(version_before, dict) or version_before.get("packageVersion") != BASELINE_VERSION:
        got = version_before.get("packageVersion") if isinstance(version_before, dict) else "unknown"
        return _stop("VOID", f"installed version is not {BASELINE_VERSION}: {got}", step="initial_version", exit_code=v_res.returncode, error_code=result["initialVersion"].get("code"))

    cli_env["MOBE_DL_BASE"] = target.dl_base if candidate_mode else DEFAULT_INSTALL_BASE
    if target.track != "stable":
        step_box["step"] = "set_track"
        t_res, track_set = _run_mobe_json(mobe_bin, ["config", "set", "updateTrack", target.track, "--json"], env=cli_env)
        result["setTrack"] = _project_config_set(track_set, t_res)
        if t_res.returncode != 0 or not isinstance(track_set, dict) or track_set.get("value") != target.track:
            return _stop("FAIL", f"mobe config set updateTrack {target.track} failed", step="set_track", exit_code=t_res.returncode, error_code=result["setTrack"].get("code"))

    clock_state = ClockShiftState()
    daemon_env = dict(cli_env)
    service_env_set = False
    init_attempted = False
    try:
        step_box["step"] = "clock_shift"
        tz_value = _compute_posix_tz_for_target(datetime.now(UTC))
        tz_moved, tz_probe = _prove_tz_works(tool_python, cli_env, tz_value)
        clock_report: dict[str, Any] = {"tzProbe": tz_probe}
        expected_local_date: str | None = None
        if tz_moved:
            clock_report["method"] = "tz_env"
            daemon_env["TZ"] = tz_value
            if isinstance(tz_probe.get("targetLocal"), str):
                expected_local_date = tz_probe["targetLocal"].split("T", 1)[0]
        else:
            clock_ok, clock_state, shift_details = _set_system_clock_to_1515(tool_python, cli_env)
            clock_report.update(method="system_clock", systemClockShift=shift_details)
            if not clock_ok:
                result["clock"] = clock_report
                return _stop("BLOCKED", "TZ did not move Python datetime.now() and system clock could not be shifted", step="clock_shift", exit_code=shift_details.get("returncode"), error_code=shift_details.get("code"))
            if isinstance(shift_details.get("afterLocal"), str):
                expected_local_date = shift_details["afterLocal"].split("T", 1)[0]
        result["clock"] = clock_report

        if use_systemd:
            step_box["step"] = "systemd_set_env"
            sd_vars = {"MOBE_NETWORK_ISOLATED": "1", "MOBE_USAGE_DISABLE": "1", "MOBE_OWNER": "probe", "MOBE_DL_BASE": cli_env["MOBE_DL_BASE"], **({"TZ": daemon_env["TZ"]} if "TZ" in daemon_env else {})}
            ok_sd, sd_rc = _set_systemd_user_env(daemon_env, sd_vars)
            if not ok_sd:
                return _stop("BLOCKED", f"systemctl --user set-environment failed (rc={sd_rc})", step="systemd_set_env", exit_code=sd_rc)
            service_env_set = True
            init_args = ["init", "--service", "--json"]
        else:
            init_args = ["init", "--no-service", "--json"]

        step_box["step"] = "init"
        init_attempted = True
        init_res, init_payload = _run_mobe_json(mobe_bin, init_args, env=daemon_env, timeout=180.0)
        result["initResult"] = _project_init(init_payload, init_res)
        if init_res.returncode != 0 or not isinstance(init_payload, dict):
            return _stop("FAIL", f"mobe {' '.join(init_args)} failed", step="init", exit_code=init_res.returncode, error_code=result["initResult"].get("code"))
        daemon_started_mono = time.monotonic()
        result["times"]["daemonStartedAt"] = _utc_now_iso()

        if use_systemd:
            step_box["step"] = "service_status_before"
            svc_res, svc_before = _run_mobe_json(mobe_bin, ["daemon", "service", "status", "--json"], env=cli_env)
            result["serviceStatusBefore"] = _project_service_status(svc_before, svc_res)
            if svc_res.returncode != 0 or not isinstance(svc_before, dict) or svc_before.get("supervision") != "supervised":
                return _stop("FAIL", "0.5.6.2 systemd user service did not reach supervised custody", step="service_status_before", exit_code=svc_res.returncode, error_code=result["serviceStatusBefore"].get("code"))

        settings_obj = _read_json_file(mobe_home / "settings.json")
        result["settingsAutoUpgradeUnset"] = settings_obj is None or "autoUpgrade" not in settings_obj

        step_box["step"] = "initial_daemon_status"
        st_res, status_before = _run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = _extract_daemon_info(status_before)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True:
            return _stop("FAIL", "initial daemon is not serving", step="initial_daemon_status", exit_code=st_res.returncode)

        step_box["step"] = "upgrade_status_before"
        up_res, up_before = _run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        for _ in range(2):
            sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
            if isinstance(sched, dict) and sched.get("nextRunAt"):
                break
            time.sleep(1.0)
            up_res, up_before = _run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        result["upgradeStatusBefore"] = _project_upgrade_status(up_before, up_res)
        next_ok, next_detail = _check_next_run_at(result["upgradeStatusBefore"], expected_local_date)
        if not next_ok:
            return _stop("VOID", next_detail, step="upgrade_status_before", exit_code=up_res.returncode)

        step_box["step"] = "wait_for_update"
        _poll_until_updated(mobe_bin, cli_env, state_dir, target, initial_daemon.get("pid"), initial_daemon.get("epoch"), daemon_started_mono, result)

        if use_systemd:
            step_box["step"] = "service_status_after"
            svc_res2, svc_after = _run_mobe_json(mobe_bin, ["daemon", "service", "status", "--json"], env=cli_env, timeout=30.0)
            if svc_res2.returncode == 0 and isinstance(svc_after, dict):
                result["serviceStatusAfter"] = _project_service_status(svc_after, svc_res2)

        step_box["step"] = "target_recheck"
        try:
            end_target = _fetch_target_wheel(target.dl_base, target.track)
        except Exception as error:
            result["targetAfterError"] = type(error).__name__
        else:
            result["targetAfter"] = {"version": end_target.version, "wheel": end_target.name, "sha256": end_target.sha256}
            if result["status"] != "PASS" and (end_target.version, end_target.sha256) != (target.version, target.sha256):
                return _stop("VOID", f"target changed during run: {target.version} -> {end_target.version}", step="target_recheck")

        if result["status"] != "PASS" and not result["reason"]:
            missing = [k for k, ok in result["checks"].items() if not ok]
            return _stop("FAIL", f"timeout after {int(WAIT_TIMEOUT_SECONDS)}s; unmet checks: {', '.join(missing)}", step="wait_for_update")
        return result
    finally:
        if use_systemd and init_attempted:
            _run_mobe_json(mobe_bin, ["daemon", "service", "uninstall", "--yes", "--json"], env=cli_env, timeout=30.0)
        if service_env_set:
            _unset_systemd_user_env(daemon_env)
        if init_attempted:
            _run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
        if result["status"] != "PASS" and init_attempted:
            result["failureDiagnostics"] = _collect_failure_diagnostics(state_dir)
        _restore_system_clock(clock_state, base_env)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe real scheduled auto-update from public 0.5.6.2.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    parser.add_argument("--candidate-dl-base", default=CANDIDATE_DL_BASE or os.environ.get("PROBE_CANDIDATE_DL_BASE") or None, help="Optional loopback http:// MOBE_DL_BASE serving a candidate stable wheel.")
    default_wheel_dir = CANDIDATE_WHEEL_DIR or os.environ.get("PROBE_CANDIDATE_WHEEL_DIR") or None
    parser.add_argument("--candidate-wheel-dir", type=Path, default=Path(default_wheel_dir) if default_wheel_dir else None, help="Optional directory containing a candidate stable wheel to serve on loopback.")
    return parser.parse_args(argv)


def _cases_for_platform() -> list[tuple[str, bool]]:
    if sys.platform.startswith("linux"):
        return [("linux-systemd-uv-elsewhere", True), ("linux-systemd", True), ("linux-unsupervised", False)]
    if sys.platform == "win32":
        return [("windows-unsupervised", False)]
    raise RuntimeError(f"unsupported platform: {sys.platform}")


def _append_result(results_path: Path, item: dict[str, Any]) -> None:
    line = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
    with results_path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
        stream.flush()
    print(line, flush=True)


def _write_summary(results: list[dict[str, Any]]) -> None:
    if not (summary_path := os.environ.get("GITHUB_STEP_SUMMARY")):
        return
    lines = ["## Autoupdate Probe Results", "", *(f"- **{item['case']}**: `{item['status']}` — {item.get('reason', '')}" for item in results)]
    with Path(summary_path).open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n\n")


def _run_all_cases(*, repo_root: Path, target_dl_base: str, target_track: str, candidate_mode: bool, results_path: Path) -> list[dict[str, Any]]:
    cases = _cases_for_platform()
    try:
        target = _fetch_target_wheel(target_dl_base, target_track)
    except Exception as error:
        results = [
            {"case": cid, "platform": sys.platform, "arch": platform.machine(), "status": "VOID",
             "failedStep": "fetch_target", "errorType": type(error).__name__,
             "reason": f"failed to read target SHA256SUMS ({type(error).__name__})", "times": {"caseStartedAt": _utc_now_iso()}}
            for cid, _ in cases
        ]
        for item in results:
            _append_result(results_path, item)
        return results

    results: list[dict[str, Any]] = []
    for cid, use_systemd in cases:
        step_box = {"step": "setup"}
        try:
            outcome = _run_case(case_id=cid, use_systemd=use_systemd, repo_root=repo_root, target=target, candidate_mode=candidate_mode, step_box=step_box)
        except Exception as error:
            outcome = {
                "case": cid, "platform": sys.platform, "arch": platform.machine(), "status": "FAIL",
                "failedStep": step_box["step"], "errorType": type(error).__name__,
                "reason": f"unexpected {type(error).__name__} at step {step_box['step']}", "times": {"caseStartedAt": _utc_now_iso()},
            }
        _append_result(results_path, outcome)
        results.append(outcome)
    return results


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")
    if args.candidate_dl_base and args.candidate_wheel_dir:
        raise ValueError("pass at most one of --candidate-dl-base or --candidate-wheel-dir")

    if args.candidate_wheel_dir is not None:
        with _LoopbackWheelServer(args.candidate_wheel_dir.resolve()) as server:
            results = _run_all_cases(repo_root=repo_root, target_dl_base=server.base_url, target_track="stable", candidate_mode=True, results_path=results_path)
    else:
        cand = bool(args.candidate_dl_base)
        dl_base = _validate_loopback_base(args.candidate_dl_base) if cand else DEFAULT_INSTALL_BASE
        results = _run_all_cases(repo_root=repo_root, target_dl_base=dl_base, target_track="stable" if cand else DEFAULT_TARGET_TRACK, candidate_mode=cand, results_path=results_path)

    _write_summary(results)
    statuses = [item.get("status") for item in results]
    return 1 if any(s in ("FAIL", "VOID") for s in statuses) or not any(s == "PASS" for s in statuses) else 0


if __name__ == "__main__":
    raise SystemExit(main())
