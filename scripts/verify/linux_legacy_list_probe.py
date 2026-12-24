#!/usr/bin/env python3
# Probe: hosted Linux scheduled auto-update continues using legacy SHA256SUMS.
# - Fill BASELINE_VERSION and BASELINE_SHA256 below with the pinned baseline
#   internal release before pushing (or pass --baseline-version /
#   --baseline-sha256). The baseline wheel is downloaded from the public
#   internal track, SHA-256 verified before install, and installed into an
#   the account HOME (mobe refuses to restart when HOME differs from it),
#   isolated XDG directories and MOBE_HOME with MOBE_NETWORK_ISOLATED=1 and
#   MOBE_SERVICE_AUTOINSTALL=0.
# - Target is the live public internal track SHA256SUMS. If the live internal
#   version equals the pinned baseline version, reports BLOCKED (never PASS).
# - Triggers the daemon's own 15:17 calendar scheduler via POSIX TZ (with the
#   same system-clock fallback used by autoupdate_probe.py). Never invokes
#   manual upgrade commands, upgrade run/apply, trigger(), or autoUpgrade
#   settings overrides. No messages or agents are created.
# - Proof of legacy manifest usage: routes MOBE_DL_BASE through a loopback
#   HTTP reverse proxy that records every request path and phase, forwards only
#   /wheel/internal/SHA256SUMS and /wheel/internal/<wheel> to dl.hyprial.com,
#   and never forwards SHA256SUMS.v2 (returning local 404 and failing the probe
#   if ever requested, avoiding public 404 cache pollution).
# - Negative control: runs the exact same scheduled update and pass evaluator
#   against a local-only fake manifest server (zero public requests) where the
#   Linux line has a corrupted SHA-256; requires the shared evaluator to FAIL
#   at scheduled_run with UPGRADE_CHECK_FAILED while leaving baseline intact.
# - Public output discipline: named fields only, no environment variables, no
#   raw stdout/stderr or local filesystem paths, allow-listed events on failure.
"""Hosted Linux probe proving scheduled auto-update reads legacy SHA256SUMS."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os
import platform
import pwd
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoupdate_probe as ap

BASELINE_VERSION = "0.5.6.3+gce98c1e"
BASELINE_SHA256 = "a72a9015cb96bb6ce08699c979ce3afb9b6a0aef4a6c40916eb0b05826635eea"

TARGET_TRACK = "internal"
ap.WAIT_TIMEOUT_SECONDS = 360.0
DOWNLOAD_TIMEOUT_SECONDS = 300.0
RECONCILE_GRACE_SECONDS = 25.0
CONTROL_FAKE_VERSION = "99.0.0"

_SAFE_WHEEL_RE = re.compile(r"mobe-[0-9][A-Za-z0-9.!+_]*-(py3-none|cp312-abi3)-[A-Za-z0-9._-]+\.whl")
_STRIP_ENV_KEYS = (
    "HARNESS_STATE_DIR", "HARNESS_SOCKET_PATH", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR",
    "UV_CACHE_DIR", "UV_INSTALL_DIR", "UV_PYTHON_INSTALL_DIR", "TZ",
)


@dataclass(frozen=True)
class BaselineConfig:
    """Validated baseline release version and expected SHA-256 digest."""

    version: str
    sha256: str


def _validate_baseline_config(version: str, sha256: str) -> tuple[BaselineConfig | None, str | None]:
    clean_ver, clean_sha = version.strip(), sha256.strip().lower()
    if not clean_ver or not clean_sha:
        return None, "BASELINE_VERSION and BASELINE_SHA256 must be filled before running"
    if not re.fullmatch(r"[0-9][A-Za-z0-9.!+_]*", clean_ver):
        return None, "BASELINE_VERSION is not a valid wheel version string"
    if not ap._DIGEST_RE.fullmatch(clean_sha):
        return None, "BASELINE_SHA256 must be a 64-character hex SHA-256 digest"
    return BaselineConfig(version=clean_ver, sha256=clean_sha), None


def _baseline_wheel_candidates(version: str, machine: str) -> tuple[str, ...]:
    return (
        f"mobe-{version}-cp312-abi3-manylinux_2_17_{machine}.manylinux2014_{machine}.whl",
        f"mobe-{version}-cp312-abi3-manylinux_2_17_{machine}.whl",
        f"mobe-{version}-py3-none-manylinux_2_17_{machine}.manylinux2014_{machine}.whl",
        f"mobe-{version}-py3-none-manylinux_2_17_{machine}.whl",
    )


def _flip_first_hex(digest: str) -> str:
    lowered = digest.lower()
    return ("0" if lowered[0] != "0" else "1") + lowered[1:]


def _build_fake_bad_digest_manifest(*, machine: str, fake_wheel_name: str, wrong_sha256: str) -> str:
    other_arch = "aarch64" if machine == "x86_64" else "x86_64"

    def _digest_for(tag: str) -> str:
        return hashlib.sha256(f"fake-{CONTROL_FAKE_VERSION}-{tag}".encode()).hexdigest()

    return "\n".join([
        f"{_digest_for('mac-arm')}  mobe-{CONTROL_FAKE_VERSION}-cp312-abi3-macosx_11_0_arm64.whl",
        f"{_digest_for('mac-x64')}  mobe-{CONTROL_FAKE_VERSION}-cp312-abi3-macosx_10_12_x86_64.whl",
        f"{_digest_for('other')}  mobe-{CONTROL_FAKE_VERSION}-cp312-abi3-manylinux_2_17_{other_arch}.manylinux2014_{other_arch}.whl",
        f"{wrong_sha256}  {fake_wheel_name}",
        f"{_digest_for('win')}  mobe-{CONTROL_FAKE_VERSION}-cp312-abi3-win_amd64.whl",
    ]) + "\n"


def _download_baseline_wheel(
    dest_dir: Path, baseline: BaselineConfig, *, dl_base: str = ap.DEFAULT_INSTALL_BASE, track: str = TARGET_TRACK
) -> tuple[Path | None, dict[str, Any]]:
    base, machine, last_status = dl_base.rstrip("/"), platform.machine(), None
    for name in _baseline_wheel_candidates(baseline.version, machine):
        url = f"{base}/wheel/{track}/{quote(name, safe='')}"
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
        if hashlib.sha256(data).hexdigest().lower() != baseline.sha256:
            return None, {"ok": False, "wheel": name, "sha256Match": False, "code": "baseline_sha256_mismatch"}
        wheel_path = dest_dir / name
        wheel_path.write_bytes(data)
        return wheel_path, {"ok": True, "wheel": name, "sha256Match": True, "sizeBytes": len(data)}
    return None, {"ok": False, "httpStatus": last_status, "code": "baseline_wheel_not_found"}


def _download_public_installer(*, dl_base: str = ap.DEFAULT_INSTALL_BASE) -> tuple[str | None, dict[str, Any]]:
    req = urllib.request.Request(f"{dl_base.rstrip('/')}/install.sh", headers={"User-Agent": "mobe-autoupdate-probe"})
    try:
        with urllib.request.urlopen(req, timeout=ap.MANIFEST_TIMEOUT_SECONDS) as resp:
            text = resp.read().decode("utf-8")
    except Exception as exc:
        return None, {"ok": False, "code": "public_installer_download_failed", "errorType": type(exc).__name__}
    if not text.strip():
        return None, {"ok": False, "code": "public_installer_empty"}
    return text, {"ok": True, "sizeBytes": len(text.encode("utf-8"))}


class _LoopbackSingleWheelServer:
    """Serve one verified baseline wheel on 127.0.0.1 for install.sh."""

    def __init__(self, wheel_path: Path, sha256: str, *, track: str = TARGET_TRACK) -> None:
        self._wheel_path, self._sha256, self._track = wheel_path, sha256.lower(), track
        self._stage: tempfile.TemporaryDirectory[str] | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def __enter__(self) -> _LoopbackSingleWheelServer:
        self._stage = tempfile.TemporaryDirectory(prefix="mobe-base-srv-")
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


class _ObservingChannelServer:
    """Loopback channel server recording every request path and blocking SHA256SUMS.v2."""

    def __init__(
        self,
        *,
        mode: str,
        track: str,
        upstream_base: str | None = None,
        fake_manifest: bytes | None = None,
        fake_wheel_name: str | None = None,
        fake_wheel_bytes: bytes | None = None,
    ) -> None:
        if mode not in ("proxy", "fake_bad_digest"):
            raise ValueError(f"invalid server mode: {mode}")
        if mode == "proxy" and not upstream_base:
            raise ValueError("proxy mode requires upstream_base")
        if mode == "fake_bad_digest" and upstream_base is not None:
            raise ValueError("fake_bad_digest mode must not accept upstream_base")
        self._mode, self._track = mode, track
        self._upstream_base = upstream_base.rstrip("/") if upstream_base else None
        self._fake_manifest = fake_manifest or b""
        self._fake_wheel_name = fake_wheel_name or ""
        self._fake_wheel_bytes = fake_wheel_bytes or b""
        self._lock = threading.Lock()
        self._phase = "init"
        self._requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def set_phase(self, phase: str) -> None:
        with self._lock:
            self._phase = phase

    def record_request(self, *, method: str, path: str, status: int, upstream_forwarded: bool) -> None:
        with self._lock:
            self._requests.append({
                "phase": self._phase, "method": method, "path": path,
                "status": status, "upstreamForwarded": upstream_forwarded, "at": ap._utc_now_iso(),
            })

    def requests_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._requests]

    def __enter__(self) -> _ObservingChannelServer:
        owner = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_bytes(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _forward_upstream(self, upstream_url: str, decoded_path: str, *, timeout: float) -> None:
                req = urllib.request.Request(upstream_url, headers={"User-Agent": "mobe-autoupdate-probe"})
                headers_sent = False
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        status = int(getattr(resp, "status", 200))
                        content_length = resp.headers.get("Content-Length")
                        content_type = resp.headers.get("Content-Type", "application/octet-stream")
                        owner.record_request(method="GET", path=decoded_path, status=status, upstream_forwarded=True)
                        self.send_response(status)
                        self.send_header("Content-Type", content_type)
                        if content_length is not None:
                            self.send_header("Content-Length", content_length)
                        self.end_headers()
                        headers_sent = True
                        while chunk := resp.read(65536):
                            self.wfile.write(chunk)
                except HTTPError as exc:
                    code = int(exc.code)
                    exc.close()
                    if not headers_sent:
                        owner.record_request(method="GET", path=decoded_path, status=code, upstream_forwarded=True)
                        self._send_bytes(code, b"upstream error\n")
                except Exception:
                    if not headers_sent:
                        owner.record_request(method="GET", path=decoded_path, status=502, upstream_forwarded=True)
                        self._send_bytes(502, b"bad gateway\n")

            def do_HEAD(self) -> None:
                decoded = unquote(urlsplit(self.path).path)
                owner.record_request(method="HEAD", path=decoded, status=405, upstream_forwarded=False)
                self._send_bytes(405, b"")

            def do_GET(self) -> None:
                decoded = unquote(urlsplit(self.path).path)
                if ".." in decoded or "\\" in decoded or any(ord(ch) < 32 for ch in decoded):
                    owner.record_request(method="GET", path="<invalid>", status=400, upstream_forwarded=False)
                    self._send_bytes(400, b"bad request\n")
                    return
                prefix = f"/wheel/{owner._track}/"
                asset = decoded[len(prefix) :] if decoded.startswith(prefix) else ""
                if not asset or "/" in asset:
                    owner.record_request(method="GET", path=decoded, status=404, upstream_forwarded=False)
                    self._send_bytes(404, b"not found\n")
                    return
                if asset == "SHA256SUMS":
                    if owner._mode == "proxy":
                        assert owner._upstream_base is not None
                        self._forward_upstream(f"{owner._upstream_base}/wheel/{owner._track}/SHA256SUMS", decoded, timeout=ap.MANIFEST_TIMEOUT_SECONDS)
                    else:
                        owner.record_request(method="GET", path=decoded, status=200, upstream_forwarded=False)
                        self._send_bytes(200, owner._fake_manifest, "text/plain; charset=utf-8")
                    return
                if _SAFE_WHEEL_RE.fullmatch(asset):
                    if owner._mode == "proxy":
                        assert owner._upstream_base is not None
                        self._forward_upstream(f"{owner._upstream_base}/wheel/{owner._track}/{quote(asset, safe='')}", decoded, timeout=DOWNLOAD_TIMEOUT_SECONDS)
                    elif asset == owner._fake_wheel_name:
                        owner.record_request(method="GET", path=decoded, status=200, upstream_forwarded=False)
                        self._send_bytes(200, owner._fake_wheel_bytes, "application/octet-stream")
                    else:
                        owner.record_request(method="GET", path=decoded, status=404, upstream_forwarded=False)
                        self._send_bytes(404, b"not found\n")
                    return
                owner.record_request(method="GET", path=decoded, status=404, upstream_forwarded=False)
                self._send_bytes(404, b"not found\n")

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


def _build_isolated_case_env(uv_bin: Path, case_root: Path) -> tuple[dict[str, str], Path]:
    isolated_home = case_root / "home"
    xdg_config, xdg_data = isolated_home / ".config", isolated_home / ".local" / "share"
    xdg_bin, xdg_cache = isolated_home / ".local" / "bin", isolated_home / ".cache"
    mobe_home = case_root / "mobe"
    for directory in (isolated_home, xdg_config, xdg_data, xdg_bin, xdg_cache):
        directory.mkdir(parents=True, exist_ok=True)
    env = ap._clean_base_env()
    for key in _STRIP_ENV_KEYS:
        env.pop(key, None)
    env.update({
        "HOME": str(isolated_home) if "--mismatched-home" in sys.argv else pwd.getpwuid(os.getuid()).pw_dir, "XDG_CONFIG_HOME": str(xdg_config),
        "XDG_DATA_HOME": str(xdg_data), "XDG_BIN_HOME": str(xdg_bin), "XDG_CACHE_HOME": str(xdg_cache),
        "MOBE_HOME": str(mobe_home), "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_SERVICE_AUTOINSTALL": "0", "MOBE_USAGE_DISABLE": "1", "MOBE_OWNER": "probe",
    })
    return ap._prepend_path(env, [xdg_bin, uv_bin.parent]), mobe_home


def _install_baseline_into_isolated_home(
    case_env: dict[str, str], *, installer_script_text: str, wheel_path: Path, baseline_sha256: str
) -> tuple[bool, Path | None, Path | None, dict[str, Any]]:
    with _LoopbackSingleWheelServer(wheel_path, baseline_sha256, track=TARGET_TRACK) as srv:
        install_env = {**case_env, "MOBE_TRACK": TARGET_TRACK, "MOBE_DL_BASE": srv.base_url}
        with tempfile.TemporaryDirectory(prefix="mobe-inst-") as raw_tmp:
            installer = Path(raw_tmp) / "install.sh"
            installer.write_text(installer_script_text, encoding="utf-8", newline="\n")
            completed = ap._run_cmd(["sh", str(installer)], env=install_env, timeout=ap.INSTALL_TIMEOUT_SECONDS)

    info: dict[str, Any] = {"ok": completed.returncode == 0, "returncode": completed.returncode, "timedOut": completed.timed_out}
    if completed.returncode != 0:
        info["error"] = ap._sanitize_free_text(completed.stderr.rpartition("mobe install:")[2])
        return False, None, None, info
    _, tool_bin_dir, tool_dir = ap._resolve_uv_paths(case_env)
    mobe_bin = tool_bin_dir / "mobe"
    if not mobe_bin.is_file():
        found = shutil.which("mobe", path=case_env.get("PATH"))
        if not found:
            info.update(ok=False, code="mobe_executable_missing")
            return False, None, None, info
        mobe_bin = Path(found)
    tool_python = tool_dir / "mobe" / "bin" / "python"
    if not tool_python.is_file():
        info.update(ok=False, code="tool_python_missing")
        return False, None, None, info
    return True, mobe_bin, tool_python, info


def _project_receipt(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    inst = payload.get("install") if isinstance(payload, dict) else None
    if not isinstance(inst, dict):
        return None
    method = inst.get("method")
    return {
        "version": inst.get("installed_version"), "wheel": inst.get("wheel_asset_name"),
        "sha256": inst.get("wheel_sha256"), "track": inst.get("track"),
        "installKind": "script" if payload.get("schema") == 1 and method == "wheel" else method,
    }


def _project_upgrade_status(payload: dict[str, Any] | None, res: ap.CmdResult) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "returncode": res.returncode, "timedOut": res.timed_out}
    out = ap._pick_scalars(payload, (
        "ok", "autoUpgradeEnabled", "installKind", "track", "currentVersion",
        "availableVersion", "availableWheel", "availableDecision", "skipReason",
        "restartRequired", "pendingRestartState", "restartHint", "code",
    ))
    out["hasPendingRestart"] = payload.get("pendingRestart") is not None
    if (avail_err := ap._sanitize_free_text(payload.get("availableError"))) is not None:
        out["availableError"] = avail_err
    if (err := ap._sanitize_free_text(payload.get("error"))) is not None:
        out["error"] = err
    if isinstance(payload.get("lastRun"), dict):
        out["lastRun"] = ap._project_last_run(payload.get("lastRun"))
    if isinstance(payload.get("scheduler"), dict):
        out["scheduler"] = ap._pick_scalars(
            payload["scheduler"],
            ("running", "active", "pending", "nextRunAt", "lastTrigger", "lastExitCode", "autoUpgradeEnabled", "lastSkipReason"),
        )
    return out


def _project_apply_log(path: Path) -> dict[str, Any]:
    """Named fields and sanitized text from the detached restart process's own log."""

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return {"present": False, "errorType": type(error).__name__}
    start = text.find("{")
    try:
        payload = json.loads(text[start:]) if start >= 0 else None
    except ValueError:
        payload = None
    out: dict[str, Any] = {"present": True, "sizeBytes": len(text), "tail": ap._sanitize_free_text(text[-1500:])}
    if isinstance(payload, dict):
        out["fields"] = ap._pick_scalars(payload, ("ok", "code", "restarted", "reason", "restartRequired"))
        out["error"] = ap._sanitize_free_text(payload.get("error"))
    return out


def _is_upgrade_status_clean(res: ap.CmdResult, payload: dict[str, Any] | None, target_version: str) -> bool:
    if res.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is not True:
        return False
    if payload.get("restartRequired") is not False or payload.get("pendingRestart") is not None or payload.get("pendingRestartState") is not None:
        return False
    if payload.get("availableError") is not None or payload.get("error") is not None or payload.get("code") is not None:
        return False
    if payload.get("currentVersion") != target_version:
        return False
    last_run = payload.get("lastRun")
    return (
        isinstance(last_run, dict) and last_run.get("ok") is True and last_run.get("skipped") is not True
        and last_run.get("error") is None and last_run.get("code") is None
    )


def _different_daemon_process(daemon: dict[str, Any], initial_pid: Any, initial_epoch: Any) -> bool:
    new_pid, new_epoch = daemon.get("pid"), daemon.get("epoch")
    return (
        isinstance(new_pid, int) and not isinstance(new_pid, bool) and new_pid > 0 and new_pid != initial_pid
        and isinstance(new_epoch, str) and bool(new_epoch) and new_epoch != initial_epoch
    )


def _receipt_matches(receipt: dict[str, Any] | None, target: ap.TargetWheel) -> bool:
    return (
        isinstance(receipt, dict) and receipt.get("track") == target.track
        and receipt.get("version") == target.version and receipt.get("wheel") == target.name
        and receipt.get("sha256") == target.sha256
    )


def _evaluate_checks(
    *,
    target: ap.TargetWheel,
    initial_pid: Any,
    initial_epoch: Any,
    events_snapshot: dict[str, Any],
    final_receipt: dict[str, Any] | None,
    final_version: dict[str, Any] | None,
    final_daemon: dict[str, Any],
    final_last_run: dict[str, Any] | None,
    upgrade_status_after_res: ap.CmdResult,
    upgrade_status_after_raw: dict[str, Any] | None,
    proxy_requests: list[dict[str, Any]],
) -> dict[str, bool]:
    legacy_path = f"/wheel/{target.track}/SHA256SUMS"
    wheel_path = f"/wheel/{target.track}/{target.name}"
    scheduled_reqs = [item for item in proxy_requests if item.get("phase") == "scheduled_update"]
    after_reqs = [item for item in proxy_requests if item.get("phase") == "after_status"]
    v2_reqs = [item for item in proxy_requests if "sha256sums.v2" in str(item.get("path", "")).lower()]
    return {
        "schedulerStartedWithSchedule": events_snapshot.get("startedSchedule") is not None,
        "proxySawLegacyManifestDuringUpdate": any(r.get("path") == legacy_path and r.get("status") == 200 for r in scheduled_reqs),
        "proxySawTargetWheelDuringUpdate": any(r.get("path") == wheel_path and r.get("status") == 200 for r in scheduled_reqs),
        "proxySawLegacyManifestAfterStatus": any(r.get("path") == legacy_path and r.get("status") == 200 for r in after_reqs),
        "proxyNeverSawV2Manifest": len(v2_reqs) == 0,
        "receiptMatchesLegacyManifest": _receipt_matches(final_receipt, target),
        "cliVersionMatchesTarget": isinstance(final_version, dict) and final_version.get("packageVersion") == target.version,
        "differentDaemonServesTarget": (
            final_daemon.get("running") is True and final_daemon.get("version") == target.version
            and _different_daemon_process(final_daemon, initial_pid, initial_epoch)
        ),
        "autoupdateLastOk": (
            isinstance(final_last_run, dict) and final_last_run.get("ok") is True
            and final_last_run.get("skipped") is not True and final_last_run.get("restartRequired") is not True
        ),
        "upgradeStatusCleanAfter": _is_upgrade_status_clean(upgrade_status_after_res, upgrade_status_after_raw, target.version),
    }


def _poll_until_settled(
    mobe_bin: Path, cli_env: dict[str, str], state_dir: Path, target: ap.TargetWheel,
    initial_pid: Any, initial_epoch: Any, daemon_started_mono: float, result: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any], dict[str, Any] | None, str | None]:
    deadline = daemon_started_mono + ap.WAIT_TIMEOUT_SECONDS
    receipt_file, last_run_file = ap._receipt_path(cli_env), state_dir / "autoupdate-last.json"
    pending_file = state_dir / "autoupdate-pending-restart.json"
    seen: dict[str, float | None] = dict.fromkeys(("scheduler", "receipt", "version", "daemon", "last_ok", "all_met", "failure"))
    last_cli_poll_mono: float | None = None
    final_version: dict[str, Any] | None = None
    final_receipt: dict[str, Any] | None = None
    final_daemon: dict[str, Any] = {}
    final_last_run: dict[str, Any] | None = None
    events_snapshot: dict[str, Any] = {}
    loop_failure: str | None = None

    def _mark(key: str, at_field: str, elapsed_field: str, now_mono: float, elapsed: float, ts: Any = None) -> None:
        if seen[key] is None:
            seen[key] = now_mono
            result["times"][at_field] = ap._utc_now_iso() if ts is None else ts
            result["times"][elapsed_field] = elapsed

    while time.monotonic() < deadline:
        now_mono = time.monotonic()
        elapsed = round(now_mono - daemon_started_mono, 2)
        events_snapshot = ap._find_scheduler_events(state_dir)
        started_ev = events_snapshot["startedSchedule"]
        scheduler_ok = started_ev is not None
        if scheduler_ok:
            _mark("scheduler", "schedulerStartedAt", "schedulerSeenElapsedSec", now_mono, elapsed, started_ev.get("ts"))

        final_receipt = _project_receipt(ap._read_json_file(receipt_file))
        receipt_ok = _receipt_matches(final_receipt, target)
        if receipt_ok:
            _mark("receipt", "receiptUpdatedAt", "receiptUpdatedElapsedSec", now_mono, elapsed)

        final_last_run = ap._project_last_run(ap._read_json_file(last_run_file))
        last_written = isinstance(final_last_run, dict)
        last_ok = last_written and final_last_run.get("ok") is True and final_last_run.get("skipped") is not True
        if last_ok:
            _mark("last_ok", "lastRunOkAt", "lastRunOkElapsedSec", now_mono, elapsed)

        if last_written and last_ok and (last_cli_poll_mono is None or (now_mono - last_cli_poll_mono) >= ap.CLI_POLL_INTERVAL_SECONDS):
            last_cli_poll_mono = now_mono
            v_res, v_payload = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
            if v_res.returncode == 0 and isinstance(v_payload, dict):
                final_version = ap._project_version(v_payload, v_res)
            d_res, d_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
            if d_res.returncode == 0 and isinstance(d_payload, dict):
                final_daemon = ap._extract_daemon_info(d_payload)

        version_ok = isinstance(final_version, dict) and final_version.get("packageVersion") == target.version
        if version_ok:
            _mark("version", "versionUpdatedAt", "versionUpdatedElapsedSec", now_mono, elapsed)
        daemon_ok = final_daemon.get("running") is True and final_daemon.get("version") == target.version and _different_daemon_process(final_daemon, initial_pid, initial_epoch)
        if daemon_ok:
            _mark("daemon", "daemonRestartedAt", "daemonRestartedElapsedSec", now_mono, elapsed)

        if scheduler_ok and receipt_ok and version_ok and daemon_ok and last_ok:
            seen["all_met"] = seen["all_met"] or now_mono
            settled = not pending_file.exists() and isinstance(final_last_run, dict) and final_last_run.get("restartRequired") is not True
            if settled or (now_mono - seen["all_met"]) >= RECONCILE_GRACE_SECONDS:
                break

        run_failed = (isinstance(final_last_run, dict) and final_last_run.get("ok") is False) or bool(events_snapshot["skipped"]) or bool(events_snapshot["failed"])
        if run_failed:
            seen["failure"] = seen["failure"] or now_mono
            if (now_mono - seen["failure"]) >= RECONCILE_GRACE_SECONDS:
                loop_failure = "scheduled_run"
                break
        time.sleep(ap.FILE_POLL_INTERVAL_SECONDS)

    if final_version is None:
        v_res, v_payload = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env, timeout=30.0)
        if v_res.returncode == 0 and isinstance(v_payload, dict):
            final_version = ap._project_version(v_payload, v_res)
    if not final_daemon:
        d_res, d_payload = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
        if d_res.returncode == 0 and isinstance(d_payload, dict):
            final_daemon = ap._extract_daemon_info(d_payload)
    final_receipt = _project_receipt(ap._read_json_file(receipt_file))
    final_last_run = ap._project_last_run(ap._read_json_file(last_run_file))
    events_snapshot = ap._find_scheduler_events(state_dir)
    result["times"]["elapsedSeconds"] = round(time.monotonic() - daemon_started_mono, 2)
    return events_snapshot, final_receipt, final_version, final_daemon, final_last_run, loop_failure


def _run_scheduled_case(
    *, case_id: str, tag: str, uv_bin: Path, baseline: BaselineConfig, baseline_wheel: Path,
    installer_script_text: str, target: ap.TargetWheel, server: _ObservingChannelServer,
    recheck_public: bool, step_box: dict[str, str],
) -> dict[str, Any]:
    step_box["step"] = "setup"
    result: dict[str, Any] = {
        "case": case_id, "platform": sys.platform, "arch": platform.machine(), "status": "FAIL", "reason": "",
        "baseline": {"version": baseline.version, "sha256": baseline.sha256, "wheel": baseline_wheel.name},
        "target": {
            "track": target.track, "source": "public_via_loopback_proxy" if recheck_public else "local_fake_bad_digest",
            "version": target.version, "wheel": target.name, "sha256": target.sha256,
        },
        "times": {"caseStartedAt": ap._utc_now_iso()}, "checks": {},
    }

    def _stop(status: str, reason: str, *, step: str | None = None, exit_code: int | None = None, error_code: Any = None) -> dict[str, Any]:
        result.update(
            status=status, reason=reason,
            **({"failedStep": step} if step is not None else {}),
            **({"exitCode": exit_code} if exit_code is not None else {}),
            **({"errorCode": error_code} if isinstance(error_code, str) and error_code else {}),
        )
        return result

    case_root = Path(tempfile.mkdtemp(prefix=f"ml-{tag}-"))
    clock_state = ap.ClockShiftState()
    mobe_bin: Path | None = None
    cli_env: dict[str, str] = {}
    state_dir = case_root / "mobe" / "state"
    init_attempted = False
    try:
        case_env, mobe_home = _build_isolated_case_env(uv_bin, case_root)
        state_dir = mobe_home / "state"

        step_box["step"] = "install_baseline"
        install_ok, mobe_bin, tool_python, result["baselineInstall"] = _install_baseline_into_isolated_home(
            case_env, installer_script_text=installer_script_text, wheel_path=baseline_wheel, baseline_sha256=baseline.sha256,
        )
        if not install_ok or mobe_bin is None or tool_python is None:
            return _stop("VOID", "failed to install baseline wheel into isolated home", step="install_baseline", exit_code=result["baselineInstall"].get("returncode"), error_code=result["baselineInstall"].get("code"))

        cli_env = {**ap._prepend_path(case_env, [mobe_bin.parent]), "MOBE_DL_BASE": server.base_url}

        step_box["step"] = "initial_version"
        v_res, version_before = ap._run_mobe_json(mobe_bin, ["version", "--json"], env=cli_env)
        result["initialVersion"] = ap._project_version(version_before, v_res)
        initial_receipt = _project_receipt(ap._read_json_file(ap._receipt_path(cli_env)))
        result["initialReceipt"] = initial_receipt
        if (
            v_res.returncode != 0 or not isinstance(version_before, dict)
            or version_before.get("packageVersion") != baseline.version
            or not isinstance(initial_receipt, dict)
            or initial_receipt.get("sha256") != baseline.sha256 or initial_receipt.get("track") != TARGET_TRACK
        ):
            return _stop("VOID", f"baseline install check failed for {baseline.version}", step="initial_version", exit_code=v_res.returncode, error_code=result["initialVersion"].get("code"))

        step_box["step"] = "clock_shift"
        daemon_env = dict(cli_env)
        tz_value = ap._compute_posix_tz_for_target(datetime.now(UTC))
        tz_moved, tz_probe = ap._prove_tz_works(tool_python, cli_env, tz_value)
        clock_report: dict[str, Any] = {"tzProbe": tz_probe}
        expected_local_date: str | None = None
        if tz_moved:
            clock_report["method"] = "tz_env"
            daemon_env["TZ"] = tz_value
            if isinstance(tz_probe.get("targetLocal"), str):
                expected_local_date = tz_probe["targetLocal"].split("T", 1)[0]
        else:
            clock_ok, clock_state, shift_details = ap._set_system_clock_to_1515(tool_python, cli_env)
            clock_report.update(method="system_clock", systemClockShift=shift_details)
            if not clock_ok:
                result["clock"] = clock_report
                return _stop("BLOCKED", "TZ did not move Python datetime.now() and system clock could not be shifted", step="clock_shift", exit_code=shift_details.get("returncode"), error_code=shift_details.get("code"))
            if isinstance(shift_details.get("afterLocal"), str):
                expected_local_date = shift_details["afterLocal"].split("T", 1)[0]
        result["clock"] = clock_report

        step_box["step"] = "init"
        init_attempted = True
        init_res, init_payload = ap._run_mobe_json(mobe_bin, ["init", "--no-service", "--json"], env=daemon_env, timeout=180.0)
        result["initResult"] = ap._project_init(init_payload, init_res)
        if init_res.returncode != 0 or not isinstance(init_payload, dict):
            return _stop("FAIL", "mobe init --no-service failed", step="init", exit_code=init_res.returncode, error_code=result["initResult"].get("code"))
        daemon_started_mono = time.monotonic()
        result["times"]["daemonStartedAt"] = ap._utc_now_iso()
        settings_obj = ap._read_json_file(mobe_home / "settings.json")
        result["settingsAutoUpgradeUnset"] = settings_obj is None or "autoUpgrade" not in settings_obj

        step_box["step"] = "initial_daemon_status"
        st_res, status_before = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env)
        initial_daemon = ap._extract_daemon_info(status_before)
        result["initialDaemon"] = initial_daemon
        if st_res.returncode != 0 or initial_daemon.get("running") is not True or initial_daemon.get("version") != baseline.version:
            return _stop("FAIL", "initial daemon is not serving baseline version", step="initial_daemon_status", exit_code=st_res.returncode)

        sv_res, sv = ap._run_mobe_json(mobe_bin, ["daemon", "service", "status", "--json"], env=cli_env)
        result["serviceStatusBefore"] = {"returncode": sv_res.returncode, **(ap._pick_scalars(sv, ("ok", "code", "installed", "attributed", "supervised", "supervision", "manager", "active")) if isinstance(sv, dict) else {})}
        step_box["step"] = "upgrade_status_before"
        server.set_phase("before_status")
        up_res, up_before = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        for _ in range(2):
            sched = up_before.get("scheduler") if isinstance(up_before, dict) else None
            if isinstance(sched, dict) and sched.get("nextRunAt"):
                break
            time.sleep(1.0)
            up_res, up_before = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env)
        result["upgradeStatusBefore"] = _project_upgrade_status(up_before, up_res)
        next_ok, next_detail = ap._check_next_run_at(result["upgradeStatusBefore"], expected_local_date)
        if not next_ok:
            return _stop("VOID", next_detail, step="upgrade_status_before", exit_code=up_res.returncode)

        step_box["step"] = "wait_for_update"
        server.set_phase("scheduled_update")
        events_snapshot, final_receipt, final_version, final_daemon, final_last_run, loop_failure = _poll_until_settled(
            mobe_bin, cli_env, state_dir, target, initial_daemon.get("pid"), initial_daemon.get("epoch"), daemon_started_mono, result,
        )

        step_box["step"] = "upgrade_status_after"
        server.set_phase("after_status")
        up_after_res, up_after_raw = ap._run_mobe_json(mobe_bin, ["daemon", "upgrade", "status", "--json"], env=cli_env, timeout=60.0)
        result["upgradeStatusAfter"] = _project_upgrade_status(up_after_raw, up_after_res)

        proxy_requests = server.requests_snapshot()
        checks = _evaluate_checks(
            target=target, initial_pid=initial_daemon.get("pid"), initial_epoch=initial_daemon.get("epoch"),
            events_snapshot=events_snapshot, final_receipt=final_receipt, final_version=final_version,
            final_daemon=final_daemon, final_last_run=final_last_run,
            upgrade_status_after_res=up_after_res, upgrade_status_after_raw=up_after_raw, proxy_requests=proxy_requests,
        )
        result.update(
            checks=checks, proxyRequests=proxy_requests, finalVersion=final_version,
            finalReceipt=final_receipt, finalDaemon=final_daemon, autoupdateLast=final_last_run, schedulerEvents=events_snapshot,
        )

        if all(checks.values()):
            result["status"] = "PASS"
            result["reason"] = (
                f"scheduled auto-update read legacy SHA256SUMS, upgraded {baseline.version} -> {target.version}, "
                f"restarted daemon pid {initial_daemon.get('pid')} -> {final_daemon.get('pid')}, and left upgrade status clean"
            )
        else:
            missing = [key for key, ok in checks.items() if not ok]
            failed_step = loop_failure or ("upgrade_status_after" if not checks["upgradeStatusCleanAfter"] else "wait_for_update")
            result.update(status="FAIL", failedStep=failed_step, reason=f"unmet checks: {', '.join(missing)}")

        if recheck_public:
            step_box["step"] = "target_recheck"
            try:
                end_target = ap._fetch_target_wheel(ap.DEFAULT_INSTALL_BASE, TARGET_TRACK)
            except Exception as error:
                result["targetAfterError"] = type(error).__name__
            else:
                result["targetAfter"] = {"version": end_target.version, "wheel": end_target.name, "sha256": end_target.sha256}
                if result["status"] != "PASS" and (end_target.version, end_target.sha256) != (target.version, target.sha256):
                    return _stop("VOID", f"target changed during run: {target.version} -> {end_target.version}", step="target_recheck")
        return result
    finally:
        if "--mismatched-home" in sys.argv and init_attempted and mobe_bin is not None:
            account_env = {**cli_env, "HOME": pwd.getpwuid(os.getuid()).pw_dir}
            result["manualRestart"] = [_try_manual_restart(mobe_bin, label, env) for label, env in (("same HOME", cli_env), ("account HOME", account_env))]
        if init_attempted and mobe_bin is not None:
            ap._run_mobe_json(mobe_bin, ["daemon", "stop", "--json"], env=cli_env, timeout=30.0)
        if result["status"] != "PASS" and init_attempted:
            result["failureDiagnostics"] = ap._collect_failure_diagnostics(state_dir)
            result["failureDiagnostics"]["applyLog"] = _project_apply_log(state_dir / "autoupdate-apply.log")
        ap._restore_system_clock(clock_state, ap._clean_base_env())
        shutil.rmtree(case_root, ignore_errors=True)


def _run_bad_digest_control(
    *, repo_root: Path, uv_bin: Path, baseline: BaselineConfig, baseline_wheel: Path, step_box: dict[str, str]
) -> dict[str, Any]:
    machine = platform.machine()
    fake_wheel_name = f"mobe-{CONTROL_FAKE_VERSION}-cp312-abi3-manylinux_2_17_{machine}.manylinux2014_{machine}.whl"
    fake_wheel_bytes = baseline_wheel.read_bytes()
    wrong_sha = _flip_first_hex(hashlib.sha256(fake_wheel_bytes).hexdigest().lower())
    fake_manifest = _build_fake_bad_digest_manifest(machine=machine, fake_wheel_name=fake_wheel_name, wrong_sha256=wrong_sha)
    local_installer_text = (repo_root / "install.sh").read_text(encoding="utf-8")

    with _ObservingChannelServer(
        mode="fake_bad_digest", track=TARGET_TRACK, upstream_base=None,
        fake_manifest=fake_manifest.encode("utf-8"), fake_wheel_name=fake_wheel_name, fake_wheel_bytes=fake_wheel_bytes,
    ) as fake_srv:
        fake_target = ap.TargetWheel(
            track=TARGET_TRACK, dl_base=fake_srv.base_url, version=CONTROL_FAKE_VERSION, name=fake_wheel_name, sha256=wrong_sha,
        )
        inner = _run_scheduled_case(
            case_id="linux-legacy-list-bad-digest-control-inner", tag="ctl", uv_bin=uv_bin, baseline=baseline,
            baseline_wheel=baseline_wheel, installer_script_text=local_installer_text, target=fake_target,
            server=fake_srv, recheck_public=False, step_box=step_box,
        )

    inner_checks = inner.get("checks") if isinstance(inner.get("checks"), dict) else {}
    proxy_reqs = inner.get("proxyRequests") if isinstance(inner.get("proxyRequests"), list) else []
    last_run = inner.get("autoupdateLast") if isinstance(inner.get("autoupdateLast"), dict) else {}
    final_version = inner.get("finalVersion") if isinstance(inner.get("finalVersion"), dict) else {}
    final_daemon = inner.get("finalDaemon") if isinstance(inner.get("finalDaemon"), dict) else {}
    control_checks = {
        "sharedEvaluatorFailed": inner.get("status") == "FAIL",
        "failedAtScheduledRun": inner.get("failedStep") == "scheduled_run",
        "schedulerStartedWithSchedule": inner_checks.get("schedulerStartedWithSchedule") is True,
        "proxySawFakeLegacyManifest": inner_checks.get("proxySawLegacyManifestDuringUpdate") is True,
        "proxySawFakeWheel": inner_checks.get("proxySawTargetWheelDuringUpdate") is True,
        "proxyNeverSawV2Manifest": inner_checks.get("proxyNeverSawV2Manifest") is True,
        "zeroUpstreamRequests": all(item.get("upstreamForwarded") is False for item in proxy_reqs),
        "autoupdateRejectedDigest": last_run.get("ok") is False and last_run.get("code") == "UPGRADE_CHECK_FAILED",
        "receiptRejected": inner_checks.get("receiptMatchesLegacyManifest") is False,
        "upgradeStatusNotClean": inner_checks.get("upgradeStatusCleanAfter") is False,
        "baselineRemainedIntact": (
            final_version.get("packageVersion") == baseline.version
            and final_daemon.get("running") is True and final_daemon.get("version") == baseline.version
        ),
    }
    passed = all(control_checks.values())
    missing = [key for key, ok in control_checks.items() if not ok]
    return {
        "case": "linux-legacy-list-bad-digest-control", "platform": sys.platform, "arch": platform.machine(),
        "status": "PASS" if passed else "FAIL",
        "reason": (
            "negative control confirmed bad Linux SHA-256 in legacy SHA256SUMS fails the shared evaluator with UPGRADE_CHECK_FAILED"
            if passed else f"negative control unmet checks: {', '.join(missing)}"
        ),
        "controlChecks": control_checks, "innerStatus": inner.get("status"), "innerFailedStep": inner.get("failedStep"),
        "innerChecks": inner_checks, "innerAutoupdateLast": last_run, "proxyRequests": proxy_reqs, "times": inner.get("times", {}),
    }


def _try_manual_restart(mobe_bin: Path, label: str, env: dict[str, str]) -> dict[str, Any]:
    completed, payload = ap._run_mobe_json(mobe_bin, ["daemon", "restart", "--yes", "--json"], env=env)
    _, status = ap._run_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=env)
    fields = payload if isinstance(payload, dict) else {}
    return {"label": label, "returncode": completed.returncode, "ok": fields.get("ok"), "code": fields.get("code"),
            "error": ap._sanitize_free_text(fields.get("error")), "daemonAfter": ap._extract_daemon_info(status)}


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Hosted Linux probe proving scheduled auto-update uses legacy SHA256SUMS.")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for results.jsonl.")
    parser.add_argument("--baseline-version", default=BASELINE_VERSION, help="Pinned baseline internal version.")
    parser.add_argument("--baseline-sha256", default=BASELINE_SHA256, help="Pinned baseline Linux wheel SHA-256.")
    parser.add_argument("--baseline-track", default=TARGET_TRACK, choices=("internal", "stable"))
    parser.add_argument("--target-wheel", type=Path, default=None)
    parser.add_argument("--skip-control", action="store_true")
    parser.add_argument("--mismatched-home", action="store_true")
    return parser.parse_args(argv)


def _abort_item(case_id: str, status: str, step: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "case": case_id, "platform": sys.platform, "arch": platform.machine(),
        "status": status, "failedStep": step, "reason": reason, "times": {"caseStartedAt": ap._utc_now_iso()}, **extra,
    }


def main(argv: list[str] | None = None) -> int:
    if not sys.platform.startswith("linux"):
        raise RuntimeError(f"linux_legacy_list_probe.py only runs on Linux; got {sys.platform}")
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("uses the account HOME: only runs on a disposable hosted runner")
    args = _parse_args(argv)
    repo_root, out_dir = Path(__file__).resolve().parents[2], args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.jsonl"
    results_path.write_text("", encoding="utf-8")
    results: list[dict[str, Any]] = []

    def _emit(item: dict[str, Any]) -> None:
        ap._append_result(results_path, item)
        results.append(item)

    baseline, baseline_err = _validate_baseline_config(args.baseline_version, args.baseline_sha256)
    if baseline is None:
        _emit(_abort_item("linux-legacy-list-public", "BLOCKED", "baseline_config", baseline_err or "invalid baseline"))
        ap._write_summary(results)
        return 1

    uv_raw = shutil.which("uv", path=ap._clean_base_env().get("PATH"))
    if not uv_raw:
        _emit(_abort_item("linux-legacy-list-public", "VOID", "uv_check", "uv was not found on PATH"))
        ap._write_summary(results)
        return 1
    uv_bin = Path(uv_raw).resolve()

    try:
        if args.target_wheel is None:
            target = ap._fetch_target_wheel(ap.DEFAULT_INSTALL_BASE, TARGET_TRACK)
        else:
            local = args.target_wheel.resolve(strict=True)
            target = ap.TargetWheel(track=TARGET_TRACK, dl_base="loopback", version=local.name.removeprefix("mobe-").split("-", 1)[0],
                                    name=local.name, sha256=hashlib.sha256(local.read_bytes()).hexdigest())
    except Exception as error:
        _emit(_abort_item("linux-legacy-list-public", "VOID", "fetch_target", f"failed to read public internal SHA256SUMS ({type(error).__name__})", errorType=type(error).__name__))
        ap._write_summary(results)
        return 1

    if target.version == baseline.version or target.sha256 == baseline.sha256:
        _emit(_abort_item(
            "linux-legacy-list-public", "BLOCKED", "target_check",
            f"public internal track still offers baseline version {target.version}",
            baseline={"version": baseline.version, "sha256": baseline.sha256},
            target={"track": target.track, "version": target.version, "wheel": target.name, "sha256": target.sha256},
        ))
        ap._write_summary(results)
        return 1

    with tempfile.TemporaryDirectory(prefix="ml-assets-") as raw_assets:
        baseline_wheel, dl_info = _download_baseline_wheel(Path(raw_assets), baseline, track=args.baseline_track)
        if baseline_wheel is None:
            _emit(_abort_item("linux-legacy-list-public", "VOID", "download_baseline", f"failed to download and verify baseline wheel {baseline.version}", baselineDownload=dl_info))
            ap._write_summary(results)
            return 1

        installer_text, inst_dl_info = _download_public_installer()
        if installer_text is None:
            _emit(_abort_item("linux-legacy-list-public", "VOID", "download_installer", "failed to download public install.sh", installerDownload=inst_dl_info))
            ap._write_summary(results)
            return 1

        pub_step = {"step": "setup"}
        try:
            if args.target_wheel is None:
                channel = _ObservingChannelServer(mode="proxy", track=TARGET_TRACK, upstream_base=ap.DEFAULT_INSTALL_BASE)
            else:
                channel = _ObservingChannelServer(
                    mode="fake_bad_digest", track=TARGET_TRACK, fake_wheel_name=target.name, fake_wheel_bytes=args.target_wheel.read_bytes(),
                    fake_manifest=_build_fake_bad_digest_manifest(machine=platform.machine(), fake_wheel_name=target.name, wrong_sha256=target.sha256).encode())
            with channel as proxy:
                public_outcome = _run_scheduled_case(
                    case_id="linux-legacy-list-public", tag="pub", uv_bin=uv_bin, baseline=baseline,
                    baseline_wheel=baseline_wheel, installer_script_text=installer_text, target=target,
                    server=proxy, recheck_public=args.target_wheel is None, step_box=pub_step,
                )
        except Exception as error:
            public_outcome = _abort_item("linux-legacy-list-public", "FAIL", pub_step["step"], f"unexpected {type(error).__name__} at step {pub_step['step']}", errorType=type(error).__name__)
        public_outcome["baselineDownload"] = dl_info
        _emit(public_outcome)
        if args.skip_control:
            ap._write_summary(results)
            return 0 if public_outcome.get("status") == "PASS" else 1

        ctl_step = {"step": "setup"}
        try:
            control_outcome = _run_bad_digest_control(repo_root=repo_root, uv_bin=uv_bin, baseline=baseline, baseline_wheel=baseline_wheel, step_box=ctl_step)
        except Exception as error:
            control_outcome = _abort_item("linux-legacy-list-bad-digest-control", "FAIL", ctl_step["step"], f"unexpected {type(error).__name__} at step {ctl_step['step']}", errorType=type(error).__name__)
        _emit(control_outcome)

    ap._write_summary(results)
    return 0 if len(results) == 2 and all(item.get("status") == "PASS" for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
