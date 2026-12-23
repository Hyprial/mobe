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
# - Time offset: computes a POSIX TZ offset for the daemon process only so its
#   local time starts about two minutes before 15:17, proves in the same
#   environment that Python's datetime.now() moved, and falls back to shifting
#   the throwaway runner's system clock (restored on exit) if TZ did not move
#   datetime.now().
# - Second target: set CANDIDATE_DL_BASE (loopback http:// URL) or
#   CANDIDATE_WHEEL_DIR (directory containing a candidate stable wheel, served
#   over loopback HTTP) at the top of this file or via CLI flags to repeat the
#   probe against a final release candidate on the stable track.
# - Public output discipline: never prints environment variables, projects only
#   explicitly named fields of every JSON answer, reduces daemon.jsonl to event
#   names, times, versions and error codes before uploading on failure, and
#   refuses to stage any failure log that matches a token pattern.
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
POLL_INTERVAL_SECONDS = 3.0
RECONCILE_GRACE_SECONDS = 15.0
MANIFEST_TIMEOUT_SECONDS = 120.0
INSTALL_TIMEOUT_SECONDS = 600.0
COMMAND_TIMEOUT_SECONDS = 120.0
TARGET_LOCAL_HOUR = 15
TARGET_LOCAL_MINUTE = 15

_PROXY_VARS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)
_SYSTEMD_PROBE_VARS = (
    "TZ", "MOBE_NETWORK_ISOLATED", "MOBE_USAGE_DISABLE", "MOBE_OWNER", "MOBE_DL_BASE",
)
_DIGEST_RE = re.compile(r"[0-9a-fA-F]{64}")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_DAEMON_LOG_FIELDS = (
    "ts", "level", "component", "event", "trigger", "phase",
    "version", "installedVersion", "resolvedVersion", "targetVersion",
    "currentVersion", "availableVersion",
    "code", "errorCode", "errorType", "exitCode",
    "pid", "epoch",
)
_EXCEPTION_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)\b")
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])")),
    ("jwt", re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])")),
    (
        "bearer",
        re.compile(
            r"\b(?:authorization\s*[:=]\s*bearer\s+|bearer\s+)(?!\[REDACTED)(?!refresh|expired|invalid|unauthorized|missing|required|failed|error)[^\s,;\"']{8,}",
            re.IGNORECASE,
        ),
    ),
    (
        "named_secret",
        re.compile(
            r"[\"']?[a-z0-9_-]*(?:access[_-]?token|refresh[_-]?token|id[_-]?token|api[_-]?key|client[_-]?secret|private[_-]?key|password|passwd)[\"']?\s*[:=]\s*[\"']?(?!\[REDACTED)[^\s,;\"']{8,}",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class TargetWheel:
    """Resolved wheel entry from a track SHA256SUMS manifest."""

    track: str
    dl_base: str
    version: str
    name: str
    sha256: str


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


def _pick_scalars(source: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(source, dict):
        return {}
    return {k: source[k] for k in keys if k in source and (source[k] is None or isinstance(source[k], (bool, int, float, str)))}


def _project_or_rc(payload: dict[str, Any] | None, rc: int, keys: tuple[str, ...]) -> dict[str, Any]:
    return _pick_scalars(payload, keys) if isinstance(payload, dict) else {"ok": False, "returncode": rc}


def _project_version(payload: dict[str, Any] | None, rc: int) -> dict[str, Any]:
    return _project_or_rc(payload, rc, ("ok", "packageVersion", "localVersion", "installKind", "track", "registry", "code"))


def _project_config_set(payload: dict[str, Any] | None, rc: int) -> dict[str, Any]:
    return _project_or_rc(payload, rc, ("ok", "key", "value", "code"))


def _project_init(payload: dict[str, Any] | None, rc: int) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": rc}
    source = payload["daemon"] if isinstance(payload.get("daemon"), dict) else payload
    out = {**_pick_scalars(payload, ("ok", "code")), **_pick_scalars(source, ("running", "pid", "epoch", "version", "phase"))}
    if isinstance(payload.get("service"), dict):
        out["service"] = _pick_scalars(payload["service"], ("ok", "skipped", "platform", "installed", "loaded", "running", "supervision", "reason"))
    return out


def _project_service_status(payload: dict[str, Any] | None, rc: int) -> dict[str, Any]:
    return _project_or_rc(
        payload, rc, ("ok", "platform", "installed", "loaded", "running", "supervision", "bootPersistent", "templateMatches", "code", "reason")
    )


def _project_upgrade_status(payload: dict[str, Any] | None, rc: int) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": rc}
    out = _pick_scalars(
        payload,
        ("ok", "autoUpgradeEnabled", "installKind", "track", "currentVersion", "availableVersion", "availableWheel", "availableDecision", "skipReason", "restartRequired", "pendingRestartState", "code"),
    )
    if "availableError" in payload:
        out["availableErrorPresent"] = bool(payload.get("availableError"))
    if isinstance(payload.get("scheduler"), dict):
        out["scheduler"] = _pick_scalars(payload["scheduler"], ("running", "active", "pending", "nextRunAt", "lastTrigger", "lastExitCode", "autoUpgradeEnabled", "lastSkipReason"))
    return out


def _project_receipt(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    inst = payload.get("install")
    if not isinstance(inst, dict):
        return {"schema": payload.get("schema")}
    return {
        "schema": payload.get("schema"),
        "install": _pick_scalars(inst, ("track", "method", "installed_at", "selected_version", "installed_version", "wheel_asset_name", "wheel_sha256", "digest_verification")),
    }


def _project_last_run(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    out = _pick_scalars(
        payload,
        ("ok", "at", "track", "resolvedVersion", "resolvedSha256", "wheelInstalled", "upgraded", "restartRequired", "skipped", "code", "declinedDowngrade"),
    )
    if isinstance(payload.get("autoRestart"), dict):
        out["autoRestart"] = _pick_scalars(payload["autoRestart"], ("scheduled",))
    if isinstance(payload.get("restart"), dict):
        r = _pick_scalars(payload["restart"], ("restarted", "awaitingConfirmation"))
        if isinstance(payload["restart"].get("after"), dict):
            r["after"] = _pick_scalars(payload["restart"]["after"], ("running", "pid", "epoch", "version"))
        out["restart"] = r
    if isinstance(payload.get("restartConfirmation"), dict):
        out["restartConfirmation"] = _pick_scalars(payload["restartConfirmation"], ("newPid", "newEpoch", "restartedAt"))
    return out


def _project_daemon_event(entry: dict[str, Any]) -> dict[str, Any]:
    return _pick_scalars(entry, _DAEMON_LOG_FIELDS)


def _platform_pattern() -> str:
    system, machine = platform.system(), platform.machine()
    if system == "Linux" and machine in ("x86_64", "aarch64"):
        return f"manylinux_[0-9]+_[0-9]+_{machine}([.]manylinux[0-9]+_{machine})?"
    if system == "Windows" and machine.upper() == "AMD64":
        return "win_amd64"
    raise RuntimeError(f"unsupported platform for probe: {system}/{machine}")


def _wheel_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(r"mobe-[0-9][A-Za-z0-9.!+_]*-(py3-none|cp312-abi3)-" + pattern + r"\.whl")


def _wheel_version(name: str) -> str:
    return name.removeprefix("mobe-").split("-", 1)[0]


def _select_wheel(manifest: str, pattern: str) -> list[tuple[str, str]]:
    accepted = _wheel_regex(pattern)
    matches: list[tuple[str, str]] = []
    for raw in manifest.split("\n"):
        fields = raw.removesuffix("\r").split()
        if len(fields) != 2 or not _DIGEST_RE.fullmatch(fields[0]):
            continue
        name = fields[1].removeprefix("*")
        if accepted.fullmatch(name):
            matches.append((fields[0].lower(), name))
    return matches


def _validate_loopback_base(url: str) -> str:
    cleaned = url.strip()
    parts = urlsplit(cleaned)
    if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS:
        raise ValueError(f"candidate MOBE_DL_BASE must be a loopback http:// URL; got {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("candidate MOBE_DL_BASE must not carry credentials")
    return cleaned.rstrip("/")


def _fetch_target_wheel(dl_base: str, track: str) -> TargetWheel:
    url = f"{dl_base.rstrip('/')}/wheel/{track}/SHA256SUMS"
    req = urllib.request.Request(url, headers={"User-Agent": "mobe-autoupdate-probe"})
    with urllib.request.urlopen(req, timeout=MANIFEST_TIMEOUT_SECONDS) as resp:
        text = resp.read().decode("utf-8")
    pattern = _platform_pattern()
    matches = _select_wheel(text, pattern)
    if len(matches) != 1:
        raise RuntimeError(f"expected exactly 1 wheel for {pattern} in track {track}; found {len(matches)}")
    sha256, name = matches[0]
    return TargetWheel(track=track, dl_base=dl_base.rstrip("/"), version=_wheel_version(name), name=name, sha256=sha256)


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


def _run_cmd(argv: list[str], *, env: dict[str, str], cwd: Path | None = None, timeout: float = COMMAND_TIMEOUT_SECONDS) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=str(cwd) if cwd is not None else None, env=env, text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=timeout, check=False)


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


def _run_mobe_json(mobe_bin: Path, args: list[str], *, env: dict[str, str], timeout: float = COMMAND_TIMEOUT_SECONDS) -> tuple[int, dict[str, Any] | None]:
    completed = _run_cmd([str(mobe_bin), *args], env=env, timeout=timeout)
    return completed.returncode, _parse_last_json_object(completed.stdout)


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


def _install_baseline_0562(
    repo_root: Path, base_env: dict[str, str]
) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    uv_path, tool_bin_dir, tool_dir = _resolve_uv_paths(base_env)
    env = _prepend_path(base_env, [tool_bin_dir, uv_path.parent])
    _receipt_path(env).unlink(missing_ok=True)
    _run_cmd([str(uv_path), "tool", "uninstall", "mobe"], env=env, timeout=60.0)

    install_env = {**env, "MOBE_TRACK": "stable", "MOBE_DL_BASE": DEFAULT_INSTALL_BASE}
    with tempfile.TemporaryDirectory(prefix="mobe-installer-0562-") as raw_tmp:
        installer = _extract_tag_installer(repo_root, Path(raw_tmp))
        if sys.platform == "win32":
            shell = shutil.which("powershell") or shutil.which("pwsh")
            if not shell:
                return False, None, None, {"ok": False, "error": "powershell_missing"}
            argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(installer)]
        else:
            argv = ["sh", str(installer)]
        completed = _run_cmd(argv, env=install_env, timeout=INSTALL_TIMEOUT_SECONDS)

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode}
    if completed.returncode != 0:
        return False, None, None, info
    mobe_bin = tool_bin_dir / ("mobe.exe" if sys.platform == "win32" else "mobe")
    if not mobe_bin.is_file():
        found = shutil.which("mobe", path=env.get("PATH"))
        if not found:
            info["ok"] = False
            info["error"] = "mobe_executable_missing"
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
        return {"ok": False, "returncode": res.returncode}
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
        "beforeUtc": before_utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "beforeLocal": now_local.isoformat(timespec="seconds"),
        "targetLocal": target_str,
        "deltaSeconds": round((target_local - now_local).total_seconds(), 2),
    }
    if sys.platform == "win32":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            details["error"] = "powershell_missing"
            return False, ClockShiftState(), details
        cmd = (
            "Stop-Service w32time -ErrorAction SilentlyContinue; "
            f"$t = [DateTime]::ParseExact('{target_str}', 'yyyy-MM-ddTHH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture); "
            "Set-Date -Date $t | Out-Null"
        )
        res = _run_cmd([shell, "-NoProfile", "-Command", cmd], env=env, timeout=30.0)
    else:
        res = _run_cmd(["sudo", "-n", "date", "-s", target_str], env=env, timeout=30.0)
    details["returncode"] = res.returncode
    if res.returncode != 0:
        return False, ClockShiftState(), details
    state = ClockShiftState(shifted=True, before_utc=before_utc, shifted_at_monotonic=time.monotonic())
    after_probe = _probe_python_local_time(python_bin, env, None)
    details.update(afterLocal=after_probe.get("local"), afterUtc=after_probe.get("utc"))
    if not _is_near_1515(after_probe):
        details["error"] = "clock_did_not_move_near_1515"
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
        return False, {"available": False, "reason": "systemctl_not_found"}
    env = _systemd_bus_env(base_env)
    show = _run_cmd([systemctl, "--user", "show-environment"], env=env, timeout=15.0)
    if show.returncode != 0:
        return False, {"available": False, "reason": "user_manager_unreachable", "returncode": show.returncode, "dbusAddressPresent": bool(env.get("DBUS_SESSION_BUS_ADDRESS"))}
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
    started_schedule: dict[str, Any] | None = None
    completed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for path in candidates:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            ev = entry.get("event")
            if ev == "autoupdate.run.started" and entry.get("trigger") == "schedule" and started_schedule is None:
                started_schedule = _project_daemon_event(entry)
            elif ev == "autoupdate.run.completed":
                completed.append(_project_daemon_event(entry))
            elif ev == "autoupdate.run.skipped":
                skipped.append(_project_daemon_event(entry))
            elif ev == "autoupdate.run.failed":
                failed.append(_project_daemon_event(entry))
    return {"startedSchedule": started_schedule, "completed": completed, "skipped": skipped, "failed": failed}


def _find_token_matches(text: str) -> dict[str, int]:
    matches: dict[str, int] = {}
    for name, pattern in _TOKEN_PATTERNS:
        count = sum(1 for _ in pattern.finditer(text))
        if count:
            matches[name] = count
    return matches


def _write_reduced_log(dest: Path, lines: list[str], count_key: str) -> dict[str, Any]:
    body = "\n".join(lines) + ("\n" if lines else "")
    token_hits = _find_token_matches(body)
    if token_hits:
        return {"present": True, "staged": False, "clean": False, "tokenKinds": sorted(token_hits)}
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(body, encoding="utf-8")
    return {"present": True, "staged": True, "clean": True, count_key: len(lines)}


def _reduce_daemon_log(src: Path, dest: Path) -> dict[str, Any]:
    if not src.is_file():
        return {"present": False}
    lines: list[str] = []
    non_json = 0
    for raw in src.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            non_json += 1
            continue
        if isinstance(entry, dict):
            reduced = _project_daemon_event(entry)
            if reduced:
                lines.append(json.dumps(reduced, ensure_ascii=False, separators=(",", ":")))
        else:
            non_json += 1
    if non_json:
        lines.append(json.dumps({"event": "probe.non_json_lines_omitted", "count": non_json}, separators=(",", ":")))
    return _write_reduced_log(dest, lines, "eventCount")


def _reduce_autoupdate_log(src: Path, dest: Path) -> dict[str, Any]:
    if not src.is_file():
        return {"present": False}
    lines: list[str] = []
    omitted = 0
    for raw in src.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            entry = json.loads(stripped)
        except ValueError:
            if _EXCEPTION_LINE_RE.match(stripped):
                lines.append(json.dumps({"errorType": stripped.split(":", 1)[0].strip()}, separators=(",", ":")))
            else:
                omitted += 1
            continue
        if isinstance(entry, dict):
            projected = _project_last_run(entry)
            if projected:
                lines.append(json.dumps(projected, ensure_ascii=False, separators=(",", ":")))
        else:
            omitted += 1
    if omitted:
        lines.append(json.dumps({"event": "probe.non_json_lines_omitted", "count": omitted}, separators=(",", ":")))
    return _write_reduced_log(dest, lines, "lineCount")


def _stage_failure_logs(case_id: str, state_dir: Path, out_dir: Path) -> dict[str, Any]:
    logs_out = out_dir / "logs" / case_id
    return {
        "daemonLog": _reduce_daemon_log(state_dir / "logs" / "daemon.jsonl", logs_out / "daemon.jsonl"),
        "autoupdateLog": _reduce_autoupdate_log(state_dir / "autoupdate.log", logs_out / "autoupdate.log"),
    }


def _make_fresh_mobe_home(case_id: str) -> Path:
    short = "sys" if "systemd" in case_id else "uns"
    return Path(tempfile.gettempdir()).resolve() / f"mp-{short}-{secrets.token_hex(3)}"


def _extract_daemon_info(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    source = payload["daemon"] if isinstance(payload.get("daemon"), dict) else payload
    return _pick_scalars(source, ("running", "pid", "epoch", "version", "phase"))


def _poll_until_updated(
    mobe_bin: Path, cli_env: dict[str, str], state_dir: Path, target: TargetWheel,
    initial_pid: Any, initial_epoch: Any, daemon_started_mono: float, result: dict[str, Any],
) -> None:
    deadline = daemon_started_mono + WAIT_TIMEOUT_SECONDS
    receipt_file, last_run_file = _receipt_path(cli_env), state_dir / "autoupdate-last.json"
    seen: dict[str, float | None] = dict.fromkeys(("scheduler", "receipt", "version", "daemon", "last_ok", "all_met", "failure"))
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

        raw_receipt = _read_json_file(receipt_file)
        final_receipt = _project_receipt(raw_receipt)
        inst = final_receipt.get("install") if isinstance(final_receipt, dict) else None
        receipt_ok = isinstance(inst, dict) and inst.get("installed_version") == target.version and inst.get("wheel_sha256") == target.sha256
        if receipt_ok:
            _mark("receipt", "receiptUpdatedAt", "receiptUpdatedElapsedSec", now_mono, elapsed)

        v_rc, v_payload = _run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        if v_rc == 0 and isinstance(v_payload, dict):
            final_version = _project_version(v_payload, v_rc)
        version_ok = isinstance(final_version, dict) and final_version.get("packageVersion") == target.version
        if version_ok:
            _mark("version", "versionUpdatedAt", "versionUpdatedElapsedSec", now_mono, elapsed)

        d_rc, d_payload = _run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        if d_rc == 0 and isinstance(d_payload, dict):
            final_daemon = _extract_daemon_info(d_payload)
        new_pid, new_epoch = final_daemon.get("pid"), final_daemon.get("epoch")
        different_process = (
            isinstance(new_pid, int) and new_pid > 0 and new_pid != initial_pid
            and (not initial_epoch or (isinstance(new_epoch, str) and new_epoch != initial_epoch))
        )
        daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target.version and different_process
        if daemon_ok:
            _mark("daemon", "daemonRestartedAt", "daemonRestartedElapsedSec", now_mono, elapsed)

        final_last_run = _project_last_run(_read_json_file(last_run_file))
        last_ok = isinstance(final_last_run, dict) and final_last_run.get("ok") is True and final_last_run.get("skipped") is not True
        if last_ok:
            _mark("last_ok", "lastRunOkAt", "lastRunOkElapsedSec", now_mono, elapsed)

        result["checks"] = {
            "schedulerStartedWithSchedule": scheduler_ok,
            "receiptMatchesTarget": receipt_ok,
            "cliVersionMatchesTarget": version_ok,
            "differentDaemonServesTarget": daemon_ok,
            "autoupdateLastOk": last_ok,
        }
        if scheduler_ok and receipt_ok and version_ok and daemon_ok and last_ok:
            if seen["all_met"] is None:
                seen["all_met"] = now_mono
            settled = isinstance(final_last_run, dict) and final_last_run.get("restartRequired") is not True
            if settled or (now_mono - seen["all_met"]) >= RECONCILE_GRACE_SECONDS:
                result["status"] = "PASS"
                result["reason"] = f"scheduled auto-update upgraded {BASELINE_VERSION} -> {target.version} and restarted daemon pid {initial_pid} -> {new_pid}"
                break

        run_failed = (isinstance(final_last_run, dict) and final_last_run.get("ok") is False) or bool(events_snapshot["skipped"]) or bool(events_snapshot["failed"])
        if run_failed:
            if seen["failure"] is None:
                seen["failure"] = now_mono
            elif (now_mono - seen["failure"]) >= RECONCILE_GRACE_SECONDS:
                result["status"] = "FAIL"
                result["reason"] = "scheduled auto-update run failed or was skipped"
                break
        time.sleep(POLL_INTERVAL_SECONDS)

    result["times"]["elapsedSeconds"] = round(time.monotonic() - daemon_started_mono, 2)
    result.update(finalVersion=final_version, finalReceipt=final_receipt, finalDaemon=final_daemon, autoupdateLast=final_last_run, schedulerEvents=events_snapshot)


def _run_case(
    *, case_id: str, use_systemd: bool, repo_root: Path, target: TargetWheel, candidate_mode: bool, out_dir: Path
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "case": case_id, "platform": sys.platform, "arch": platform.machine(), "status": "FAIL", "reason": "",
        "target": {"track": target.track, "dlBase": target.dl_base, "version": target.version, "wheel": target.name, "sha256": target.sha256},
        "times": {"caseStartedAt": _utc_now_iso()},
        "checks": dict.fromkeys(("schedulerStartedWithSchedule", "receiptMatchesTarget", "cliVersionMatchesTarget", "differentDaemonServesTarget", "autoupdateLastOk"), False),
    }

    def _stop(status: str, reason: str) -> dict[str, Any]:
        result["status"], result["reason"] = status, reason
        return result

    base_env = _clean_base_env()
    if use_systemd:
        base_env = _systemd_bus_env(base_env)
        available, result["systemdProbe"] = _probe_systemd_user_manager(base_env)
        if not available:
            return _stop("BLOCKED", "systemd user manager unavailable on hosted runner")

    if target.version == BASELINE_VERSION and not candidate_mode:
        return _stop("VOID", f"target track {target.track!r} offers {target.version}, same as baseline {BASELINE_VERSION}")

    install_ok, mobe_bin, tool_python, result["baselineInstall"] = _install_baseline_0562(repo_root, base_env)
    if not install_ok or mobe_bin is None or tool_python is None:
        return _stop("VOID", "failed to install 0.5.6.2 with v0.5.6.2 installer")

    uv_path, tool_bin_dir, _ = _resolve_uv_paths(base_env)
    mobe_home = _make_fresh_mobe_home(case_id)
    state_dir = mobe_home / "state"

    cli_env = _prepend_path(base_env, [tool_bin_dir, uv_path.parent])
    cli_env.update({"MOBE_HOME": str(mobe_home), "MOBE_NETWORK_ISOLATED": "1", "MOBE_USAGE_DISABLE": "1", "MOBE_OWNER": "probe"})
    if use_systemd:
        cli_env.pop("MOBE_SERVICE_AUTOINSTALL", None)
    else:
        cli_env["MOBE_SERVICE_AUTOINSTALL"] = "0"
    cli_env.pop("HARNESS_STATE_DIR", None)
    cli_env.pop("HARNESS_SOCKET_PATH", None)

    rc, version_before = _run_mobe_json(mobe_bin, ["version", "--json"], env={**cli_env, "MOBE_DL_BASE": DEFAULT_INSTALL_BASE})
    result["initialVersion"] = _project_version(version_before, rc)
    if rc != 0 or not isinstance(version_before, dict) or version_before.get("packageVersion") != BASELINE_VERSION:
        got = version_before.get("packageVersion") if isinstance(version_before, dict) else "unknown"
        return _stop("VOID", f"installed version is not {BASELINE_VERSION}: {got}")

    cli_env["MOBE_DL_BASE"] = target.dl_base if candidate_mode else DEFAULT_INSTALL_BASE
    if target.track != "stable":
        rc, track_set = _run_mobe_json(mobe_bin, ["config", "set", "updateTrack", target.track, "--json"], env=cli_env)
        result["setTrack"] = _project_config_set(track_set, rc)
        if rc != 0 or not isinstance(track_set, dict) or track_set.get("value") != target.track:
            return _stop("FAIL", f"mobe config set updateTrack {target.track} failed")

    clock_state = ClockShiftState()
    daemon_env = dict(cli_env)
    service_env_set = False
    daemon_started = False
    try:
        tz_value = _compute_posix_tz_for_target(datetime.now(UTC))
        tz_moved, tz_probe = _prove_tz_works(tool_python, cli_env, tz_value)
        clock_report: dict[str, Any] = {"tzProbe": tz_probe}
        if tz_moved:
            clock_report["method"] = "tz_env"
            daemon_env["TZ"] = tz_value
        else:
            clock_ok, clock_state, shift_details = _set_system_clock_to_1515(tool_python, cli_env)
            clock_report.update(method="system_clock", systemClockShift=shift_details)
            if not clock_ok:
                result["clock"] = clock_report
                return _stop("BLOCKED", "TZ did not move Python datetime.now() and system clock could not be shifted")
        result["clock"] = clock_report

        if use_systemd:
            sd_vars = {"MOBE_NETWORK_ISOLATED": "1", "MOBE_USAGE_DISABLE": "1", "MOBE_OWNER": "probe", "MOBE_DL_BASE": cli_env["MOBE_DL_BASE"]}
            if "TZ" in daemon_env:
                sd_vars["TZ"] = daemon_env["TZ"]
            ok_sd, sd_rc = _set_systemd_user_env(daemon_env, sd_vars)
            if not ok_sd:
                return _stop("BLOCKED", f"systemctl --user set-environment failed (rc={sd_rc})")
            service_env_set = True
            init_args = ["init", "--service", "--json"]
        else:
            init_args = ["init", "--no-service", "--json"]

        init_rc, init_payload = _run_mobe_json(mobe_bin, init_args, env=daemon_env, timeout=180.0)
        result["initResult"] = _project_init(init_payload, init_rc)
        if init_rc != 0 or not isinstance(init_payload, dict):
            return _stop("FAIL", f"mobe {' '.join(init_args)} failed (rc={init_rc})")
        daemon_started = True
        daemon_started_mono = time.monotonic()
        result["times"]["daemonStartedAt"] = _utc_now_iso()

        if use_systemd:
            svc_rc, svc_before = _run_mobe_json(mobe_bin, ["daemon", "service", "status", "--json"], env=cli_env)
            result["serviceStatusBefore"] = _project_service_status(svc_before, svc_rc)
            if svc_rc != 0 or not isinstance(svc_before, dict) or svc_before.get("supervision") != "supervised":
                return _stop("FAIL", "0.5.6.2 systemd user service did not reach supervised custody")

        settings_obj = _read_json_file(mobe_home / "settings.json")
        result["settingsAutoUpgradeUnset"] = settings_obj is None or "autoUpgrade" not in settings_obj

        st_rc, status_before = _run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = _extract_daemon_info(status_before)
        result["initialDaemon"] = initial_daemon
        if st_rc != 0 or initial_daemon.get("running") is not True:
            return _stop("FAIL", f"initial daemon is not serving (rc={st_rc})")

        up_rc, up_before = _run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        result["upgradeStatusBefore"] = _project_upgrade_status(up_before, up_rc)

        _poll_until_updated(
            mobe_bin, cli_env, state_dir, target, initial_daemon.get("pid"), initial_daemon.get("epoch"), daemon_started_mono, result
        )

        if use_systemd:
            svc_rc2, svc_after = _run_mobe_json(mobe_bin, ["daemon", "service", "status", "--json"], env=cli_env, timeout=30.0)
            if svc_rc2 == 0 and isinstance(svc_after, dict):
                result["serviceStatusAfter"] = _project_service_status(svc_after, svc_rc2)

        if result["status"] != "PASS" and not result["reason"]:
            missing = [key for key, passed in result["checks"].items() if not passed]
            return _stop("FAIL", f"timeout after {int(WAIT_TIMEOUT_SECONDS)}s; unmet checks: {', '.join(missing)}")
        return result
    finally:
        if use_systemd and daemon_started:
            _run_mobe_json(mobe_bin, ["daemon", "service", "uninstall", "--yes", "--json"], env=cli_env, timeout=30.0)
        if service_env_set:
            _unset_systemd_user_env(daemon_env)
        if daemon_started:
            _run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
        if result["status"] != "PASS":
            result["failureLogs"] = _stage_failure_logs(case_id, state_dir, out_dir)
        _restore_system_clock(clock_state, base_env)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe real scheduled auto-update from public 0.5.6.2.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl and failure logs.")
    parser.add_argument("--candidate-dl-base", default=CANDIDATE_DL_BASE or os.environ.get("PROBE_CANDIDATE_DL_BASE") or None, help="Optional loopback http:// MOBE_DL_BASE serving a candidate stable wheel.")
    default_wheel_dir = CANDIDATE_WHEEL_DIR or os.environ.get("PROBE_CANDIDATE_WHEEL_DIR") or None
    parser.add_argument("--candidate-wheel-dir", type=Path, default=Path(default_wheel_dir) if default_wheel_dir else None, help="Optional directory containing a candidate stable wheel to serve on loopback.")
    return parser.parse_args(argv)


def _cases_for_platform() -> list[tuple[str, bool]]:
    if sys.platform.startswith("linux"):
        return [("linux-systemd", True), ("linux-unsupervised", False)]
    if sys.platform == "win32":
        return [("windows-unsupervised", False)]
    raise RuntimeError(f"unsupported platform: {sys.platform}")


def _write_summary(results: list[dict[str, Any]]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    lines = ["## Autoupdate Probe Results", ""]
    for item in results:
        lines.append(f"- **{item['case']}**: `{item['status']}` — {item.get('reason', '')}")
    with Path(summary_path).open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n\n")


def _run_all_cases(*, repo_root: Path, target_dl_base: str, target_track: str, candidate_mode: bool, out_dir: Path) -> list[dict[str, Any]]:
    cases = _cases_for_platform()
    try:
        target = _fetch_target_wheel(target_dl_base, target_track)
    except Exception as error:
        return [
            {"case": cid, "platform": sys.platform, "arch": platform.machine(), "status": "VOID",
             "reason": f"failed to read target SHA256SUMS ({type(error).__name__})", "times": {"caseStartedAt": _utc_now_iso()}}
            for cid, _ in cases
        ]
    return [
        _run_case(case_id=cid, use_systemd=sd, repo_root=repo_root, target=target, candidate_mode=candidate_mode, out_dir=out_dir)
        for cid, sd in cases
    ]


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.candidate_dl_base and args.candidate_wheel_dir:
        raise ValueError("pass at most one of --candidate-dl-base or --candidate-wheel-dir")

    if args.candidate_dl_base:
        results = _run_all_cases(repo_root=repo_root, target_dl_base=_validate_loopback_base(args.candidate_dl_base), target_track="stable", candidate_mode=True, out_dir=out_dir)
    elif args.candidate_wheel_dir is not None:
        with _LoopbackWheelServer(args.candidate_wheel_dir.resolve()) as server:
            results = _run_all_cases(repo_root=repo_root, target_dl_base=server.base_url, target_track="stable", candidate_mode=True, out_dir=out_dir)
    else:
        results = _run_all_cases(repo_root=repo_root, target_dl_base=DEFAULT_INSTALL_BASE, target_track=DEFAULT_TARGET_TRACK, candidate_mode=False, out_dir=out_dir)

    results_path = out_dir / "results.jsonl"
    with results_path.open("w", encoding="utf-8") as stream:
        for item in results:
            line = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
            stream.write(line + "\n")
            print(line, flush=True)

    _write_summary(results)
    statuses = [item.get("status") for item in results]
    return 1 if any(s in ("FAIL", "VOID") for s in statuses) or not any(s == "PASS" for s in statuses) else 0


if __name__ == "__main__":
    raise SystemExit(main())
