# Decision record (F2 §5 private GUI host & Node browser bridge, 2026-12-14):
# - Isolates the process-group/GUI-host/browser-bridge runtime helpers from
#   S7..S10 segment orchestration so every module stays well below the 1000-line
#   structural limit.
# - build_browser_child_env uses an explicit headless allowlist (omitting
#   ambient DISPLAY, WAYLAND_DISPLAY, DBUS_SESSION_BUS_ADDRESS, unrelated
#   credentials, MOBE_*/HARNESS_* secrets, proxies, and Node/loader injection
#   hooks) plus isolated 0700 home/XDG (including task-owned XDG_RUNTIME_DIR)
#   and temp dirs while preserving MOBE_BROWSER_EXECUTABLE and
#   PLAYWRIGHT_BROWSERS_PATH.
# - start_isolated_gui_host requires ok=True, record_version=1,
#   backend_driver=="daemon", explicit boolean live_source matching mode,
#   loopback HTTP URL with no userinfo, and 0600 launch.url matching the
#   product producer (http://<loopback>:<port>/#grant=<token>). Discards stderr
#   with DEVNULL and enforces birth-identity-fenced owned process-group and
#   descendant teardown (rejecting birth-less group signals while keeping
#   verified same-group descendants-after-leader-exit cleanup).
# - invoke_browser_acceptance observes the private TMPDIR/chromium.pid handoff
#   while Node is alive (mirroring _gui_browser/session.py same-parent/PGID and
#   birth checks), allows normal Node close first, tears down any verified
#   detached Chromium group on crash/timeout/ScenarioTimeout, reports
#   incomplete/unverifiable browser teardown as REGISTRY_OUTCOME_UNKNOWN without
#   registry cleanup reentry, and treats definite pre-interaction BLOCKED with
#   no Chromium spawn normally.
# - parse_browser_stdout_report requires child exit code 0, one single JSON
#   line with no extra blank lines or duplicate keys, presence-enforced fields
#   with no explicit null optionals, agreed fixed browser codes, and treats
#   PASS with any false boolean as a protocol violation latching
#   REGISTRY_OUTCOME_UNKNOWN.
"""Private isolated mobe gui host and Node browser bridge helpers for E2E-034."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mobe.kernel import (
    darwin_group_has_live_members,
    linux_group_has_live_members,
    process_birth_identity,
)

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import sanitized_env  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    ScenarioFailure,
    SegmentVerdict,
    redact_structure,
)
from _org_network_membership_registry import RunDefaultTracker  # noqa: E402
from _org_network_membership_topology import is_canonical_uuid4  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_ACCEPTANCE_SCRIPT_RELPATH = "gui/tests/acceptance/org/staging-org-request.mjs"
GUI_HOST_STARTUP_TIMEOUT_SECONDS = 120.0
GUI_HOST_STOP_TIMEOUT_SECONDS = 20.0
BROWSER_RUN_TIMEOUT_SECONDS = 180.0
_PROXY_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"})
_BROWSER_ENV_ALLOWLIST = frozenset(
    {
        "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM",
        "FONTCONFIG_PATH", "FONTCONFIG_FILE", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "USER", "LOGNAME", "MOBE_BROWSER_EXECUTABLE", "PLAYWRIGHT_BROWSERS_PATH",
    }
)
_LOOPBACK = "127.0.0.1,localhost,::1"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_GRANT_FRAGMENT_RE = re.compile(r"^grant=[A-Za-z0-9._~%-]+$", re.ASCII)
_PID_TEXT_RE = re.compile(r"^\d+$", re.ASCII)
_MAX_PID = 2_147_483_647
_BROWSER_NORMAL_CLOSE_GRACE_SECONDS = 2.0
_ALLOWED_MODES = frozenset({"build", "live-source"})
_ALLOWED_STATUSES = frozenset({"PASS", "FAIL", "BLOCKED"})
_ALLOWED_BROWSER_BLOCKED_CODES = frozenset({"BRIDGE_INPUT_INVALID", "BROWSER_UNAVAILABLE"})
_ALLOWED_BROWSER_FAIL_CODES = frozenset(
    {"GUI_ACCEPTANCE_FAILED", "ORG_REGISTRY_UNAVAILABLE", "REGISTRY_OUTCOME_UNKNOWN"}
)
_REQUIRED_BRIDGE_KEYS = frozenset({"status", "addressMatches", "v1Rejected", "joinedExpectedOrg"})
_ALLOWED_BRIDGE_KEYS = _REQUIRED_BRIDGE_KEYS | frozenset({"code", "stopReason"})
_STDIN_KEYS = ("mode", "authorityLaunchUrl", "joinerLaunchUrl", "orgName", "orgId", "orgAddress")


@dataclass(slots=True)
class TrackedProcessGroup:
    """One runner-owned process group fenced by its leader's birth identity."""

    pgid: int
    leader_pid: int
    birth: str | None


@dataclass(slots=True)
class GuiHostHandle:
    """One runner-owned isolated ``mobe gui --stdin-stop`` session host."""

    process: subprocess.Popen[str]
    url: str
    port: int
    handoff_path: Path
    launch_url: str
    root: Path
    group: TrackedProcessGroup
    extra_groups: tuple[TrackedProcessGroup, ...] = ()


def capture_process_group(proc: subprocess.Popen[Any]) -> TrackedProcessGroup:
    """Capture the process group and leader birth identity for a newly spawned child."""

    return TrackedProcessGroup(pgid=proc.pid, leader_pid=proc.pid, birth=process_birth_identity(proc.pid))


def _valid_child_pid(value: Any) -> int | None:
    if type(value) is not int or value < 1 or value > _MAX_PID:
        return None
    if value == os.getpid() or (hasattr(os, "getpgrp") and value == os.getpgrp()):
        return None
    return value


def _process_ppid(pid: int) -> int | None:
    valid_pid = _valid_child_pid(pid)
    if valid_pid is None:
        return None
    if sys.platform.startswith("linux"):
        try:
            text = Path(f"/proc/{valid_pid}/stat").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
        closing = text.rfind(")")
        fields = text[closing + 2 :].split() if closing >= 0 else []
        try:
            return int(fields[1]) if len(fields) > 1 else None
        except ValueError:
            return None
    try:
        res = subprocess.run(["ps", "-o", "ppid=", "-p", str(valid_pid)], capture_output=True, text=True, timeout=5.0, check=False)
        return int(res.stdout.strip()) if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _capture_child_reported_group(raw_pid: Any, parent_pid: int) -> TrackedProcessGroup | None:
    pid = _valid_child_pid(raw_pid)
    if pid is None or pid == parent_pid or not hasattr(os, "getpgid"):
        return None
    try:
        pgid = os.getpgid(pid)
    except OSError:
        return None
    birth = process_birth_identity(pid)
    if birth is None or pgid != pid or _process_ppid(pid) != parent_pid:
        return None
    return TrackedProcessGroup(pgid=pid, leader_pid=pid, birth=birth)


def _group_has_live_members(pgid: int) -> bool:
    valid_pgid = _valid_child_pid(pgid)
    if valid_pgid is None or not hasattr(os, "killpg"):
        return False
    try:
        os.killpg(valid_pgid, 0)
    except (ProcessLookupError, OverflowError, ValueError):
        return False
    except PermissionError:
        return True
    if sys.platform.startswith("linux") and linux_group_has_live_members(valid_pgid) is False:
        return False
    if sys.platform == "darwin" and darwin_group_has_live_members(valid_pgid) is False:
        return False
    return True


def _parse_pid_text(raw: str) -> int | None:
    if _PID_TEXT_RE.fullmatch(raw) is None:
        return None
    try:
        return _valid_child_pid(int(raw))
    except ValueError:
        return None


def _safe_getpgid(pid: int) -> int | None:
    valid_pid = _valid_child_pid(pid)
    if valid_pid is None or not hasattr(os, "getpgid"):
        return None
    try:
        return os.getpgid(valid_pid)
    except (OSError, OverflowError, ValueError):
        return None


def _group_safe_to_signal(group: TrackedProcessGroup) -> bool:
    if group.birth is None:
        return False
    if not _group_has_live_members(group.pgid):
        return False
    observed = process_birth_identity(group.leader_pid)
    if observed is not None and observed != group.birth:
        return False
    return True


def _wait_group_dead(group: TrackedProcessGroup, *, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _group_has_live_members(group.pgid):
            return True
        time.sleep(0.05)
    return not _group_has_live_members(group.pgid)


def _kill_tracked_group(group: TrackedProcessGroup, *, wait_seconds: float = 5.0) -> None:
    if not _group_safe_to_signal(group):
        return
    step_wait = min(wait_seconds, 2.0)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not _group_safe_to_signal(group):
            return
        try:
            os.killpg(group.pgid, sig)
        except OSError:
            pass
        deadline = time.monotonic() + step_wait
        while time.monotonic() < deadline:
            if not _group_has_live_members(group.pgid):
                return
            time.sleep(0.05)


def _close_proc_pipes(proc: subprocess.Popen[str]) -> None:
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _terminate_process_group(
    proc: subprocess.Popen[str],
    *,
    group: TrackedProcessGroup | None = None,
    extra_groups: Sequence[TrackedProcessGroup] = (),
    wait_seconds: float = 5.0,
) -> None:
    try:
        grp = group if group is not None else capture_process_group(proc)
        if proc.poll() is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                if _group_safe_to_signal(grp):
                    try:
                        os.killpg(grp.pgid, sig)
                    except OSError:
                        pass
                else:
                    try:
                        proc.terminate() if sig == signal.SIGTERM else proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=wait_seconds)
                    break
                except subprocess.TimeoutExpired:
                    continue
        _kill_tracked_group(grp, wait_seconds=wait_seconds)
        for child_grp in extra_groups:
            _kill_tracked_group(child_grp, wait_seconds=wait_seconds)
    finally:
        _close_proc_pipes(proc)


def _default_playwright_cache(source: Mapping[str, str]) -> Path | None:
    if sys.platform == "darwin":
        candidates = [Path.home() / "Library" / "Caches" / "ms-playwright"]
    else:
        candidates = []
        xdg_cache = source.get("XDG_CACHE_HOME", "").strip()
        if xdg_cache:
            candidates.append(Path(xdg_cache).expanduser() / "ms-playwright")
        candidates.append(Path.home() / ".cache" / "ms-playwright")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate.resolve()
    return None


def build_gui_host_env(
    daemon_root: Path,
    *,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a scrubbed environment for ``mobe gui`` without MOBE_OWNER or staging secrets."""

    source = dict(os.environ) if base_env is None else dict(base_env)
    env = {
        key: value
        for key, value in sanitized_env(source).items()
        if (key == "MOBE_ACTOR_BACKEND" or not key.startswith(("MOBE_", "HARNESS_")))
        and key not in _PROXY_KEYS
    }
    user_dir = daemon_root / "user"
    user_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(user_dir, 0o700)
    env.update(
        {
            "HOME": str(user_dir),
            "MOBE_HOME": str(daemon_root / "home"),
            "HARNESS_STATE_DIR": str(daemon_root / "state"),
            "MOBE_SERVICE_AUTOINSTALL": "0",
            "MOBE_DAEMON_AUTOSTART": "0",
            "NO_PROXY": _LOOPBACK,
            "no_proxy": _LOOPBACK,
        }
    )
    return env


def build_browser_child_env(
    browser_root: Path,
    *,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build an explicitly allowlisted isolated environment for the Node browser runner."""

    source = dict(os.environ) if base_env is None else dict(base_env)
    env = {
        key: value
        for key, value in source.items()
        if key in _BROWSER_ENV_ALLOWLIST and isinstance(value, str) and value
    }
    isolated_dirs = {
        "HOME": browser_root / "user",
        "XDG_CONFIG_HOME": browser_root / "xdg-config",
        "XDG_CACHE_HOME": browser_root / "xdg-cache",
        "XDG_DATA_HOME": browser_root / "xdg-data",
        "XDG_STATE_HOME": browser_root / "xdg-state",
        "XDG_RUNTIME_DIR": browser_root / "xdg-runtime",
        "TMPDIR": browser_root / "tmp",
        "TMP": browser_root / "tmp",
        "TEMP": browser_root / "tmp",
        "npm_config_cache": browser_root / "npm-cache",
    }
    for path in set(isolated_dirs.values()):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    if not env.get("PLAYWRIGHT_BROWSERS_PATH", "").strip():
        default_cache = _default_playwright_cache(source)
        if default_cache is not None:
            env["PLAYWRIGHT_BROWSERS_PATH"] = str(default_cache)
    env.update({key: str(path) for key, path in isolated_dirs.items()})
    env.update({"NO_PROXY": _LOOPBACK, "no_proxy": _LOOPBACK})
    return env


def _validate_loopback_http_url(
    raw_url: Any,
    expected_port: int | None,
    *,
    require_grant: bool,
    expected_origin: tuple[str, str, int] | None = None,
    step: str,
    code: str,
) -> tuple[str, tuple[str, str, int]]:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ScenarioFailure("GUI URL was missing or empty", step=step, item="mobe.gui", code=code)
    cleaned = raw_url.strip()
    try:
        parsed = urlsplit(cleaned)
        parsed_port = parsed.port
    except ValueError:
        raise ScenarioFailure("GUI URL could not be parsed", step=step, item="mobe.gui", code=code) from None
    if (
        parsed.scheme != "http"
        or parsed.hostname not in _LOOPBACK_HOSTS
        or parsed_port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query != ""
    ):
        raise ScenarioFailure("GUI URL failed loopback HTTP validation", step=step, item="mobe.gui", code=code)
    if expected_port is not None and parsed_port != expected_port:
        raise ScenarioFailure("GUI URL port did not match startup record", step=step, item="mobe.gui", code=code)
    origin = (parsed.scheme, parsed.hostname, parsed_port)
    if expected_origin is not None and origin != expected_origin:
        raise ScenarioFailure("GUI launch URL origin did not match startup record", step=step, item="mobe.gui", code=code)
    if require_grant:
        if _GRANT_FRAGMENT_RE.fullmatch(parsed.fragment) is None:
            raise ScenarioFailure("GUI launch URL missing valid #grant=<token> fragment", step=step, item="mobe.gui", code=code)
    elif parsed.fragment != "":
        raise ScenarioFailure("GUI base URL must not carry a fragment", step=step, item="mobe.gui", code=code)
    return cleaned, origin


def _validate_gui_startup_record(
    record: Any,
    daemon_root: Path,
    *,
    mode: str,
    step: str,
) -> tuple[str, int, Path, str]:
    if (
        not isinstance(record, Mapping)
        or record.get("ok") is not True
        or type(record.get("record_version")) is not int
        or record["record_version"] != 1
        or record.get("backend_driver") != "daemon"
        or type(record.get("live_source")) is not bool
        or record["live_source"] is not (mode == "live-source")
    ):
        raise ScenarioFailure("mobe gui startup record invalid", step=step, item="mobe.gui", code="GUI_HOST_INVALID")
    raw_port = record.get("port")
    if type(raw_port) is not int or not (1 <= raw_port <= 65535):
        raise ScenarioFailure("mobe gui startup record had invalid port", step=step, item="mobe.gui", code="GUI_HOST_INVALID")
    url, origin = _validate_loopback_http_url(record.get("url"), raw_port, require_grant=False, step=step, code="GUI_HOST_INVALID")
    handoff_raw = record.get("handoff_path")
    if not isinstance(handoff_raw, str) or not handoff_raw:
        raise ScenarioFailure("mobe gui startup record missing handoff_path", step=step, item="mobe.gui", code="GUI_HOST_INVALID")
    candidate = Path(handoff_raw)
    try:
        st = os.lstat(candidate)
        resolved = candidate.resolve(strict=True)
        resolved_root = daemon_root.resolve(strict=True)
    except OSError:
        raise ScenarioFailure("mobe gui handoff_path was unreadable", step=step, item="mobe.gui", code="GUI_HOST_INVALID") from None
    if (
        not stat.S_ISREG(st.st_mode)
        or stat.S_ISLNK(st.st_mode)
        or stat.S_IMODE(st.st_mode) != 0o600
        or resolved.name != "launch.url"
        or (hasattr(os, "geteuid") and st.st_uid != os.geteuid())
        or not resolved.is_relative_to(resolved_root)
    ):
        raise ScenarioFailure("mobe gui handoff_path failed ownership or mode checks", step=step, item="mobe.gui", code="GUI_HOST_INVALID")
    try:
        launch_raw = resolved.read_text(encoding="utf-8").strip()
    except OSError:
        raise ScenarioFailure("mobe gui launch.url could not be read", step=step, item="mobe.gui", code="GUI_HOST_INVALID") from None
    launch_url, _ = _validate_loopback_http_url(
        launch_raw, raw_port, require_grant=True, expected_origin=origin, step=step, code="GUI_HOST_INVALID",
    )
    return url, raw_port, resolved, launch_url


def _protect_launch_url(launch_url: str, base_url: str, handoff_path: Path, protected: set[str]) -> None:
    protected.add(launch_url)
    protected.add(base_url)
    protected.add(str(handoff_path))
    parsed = urlsplit(launch_url)
    if parsed.fragment:
        protected.add(parsed.fragment)
        _, sep, val = parsed.fragment.partition("=")
        if sep and len(val) >= 4:
            protected.add(val)


def _read_single_line_with_timeout(stream: Any, timeout: float) -> str | None:
    box: list[str] = []

    def _reader() -> None:
        try:
            line = stream.readline()
            if isinstance(line, str) and line:
                box.append(line)
        except Exception:
            pass

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    if thread.is_alive() or not box:
        return None
    return box[0]


def start_isolated_gui_host(
    executable: Path,
    daemon: Any,
    *,
    mode: str = "build",
    protected: set[str],
    step: str = "agent-run-gui-start",
    timeout: float = GUI_HOST_STARTUP_TIMEOUT_SECONDS,
    base_env: Mapping[str, str] | None = None,
) -> GuiHostHandle:
    """Launch ``mobe gui --no-open --json --port 0 --stdin-stop`` (plus ``--live-source`` when requested)."""

    if mode not in _ALLOWED_MODES:
        raise ScenarioFailure("invalid GUI mode requested", step=step, item="mobe.gui", code="GUI_MODE_INVALID")
    daemon_root = Path(daemon.root)
    argv = [str(executable), "gui", "--no-open", "--json", "--port", "0", "--stdin-stop"]
    if mode == "live-source":
        argv.append("--live-source")
    proc = subprocess.Popen(
        argv,
        env=build_gui_host_env(daemon_root, base_env=base_env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    group = capture_process_group(proc)
    extra_groups: list[TrackedProcessGroup] = []
    try:
        raw_line = _read_single_line_with_timeout(proc.stdout, timeout)
        if raw_line is None:
            raise ScenarioFailure("mobe gui did not emit a startup record before timeout", step=step, item="mobe.gui", code="GUI_HOST_TIMEOUT")
        try:
            parsed = json.loads(raw_line)
        except (ValueError, json.JSONDecodeError):
            raise ScenarioFailure("mobe gui emitted non-JSON startup output", step=step, item="mobe.gui", code="GUI_HOST_INVALID") from None
        if isinstance(parsed, Mapping):
            for pid_key in ("frontend_pid", "assets_pid"):
                child_grp = _capture_child_reported_group(parsed.get(pid_key), proc.pid)
                if child_grp is not None:
                    extra_groups.append(child_grp)
        url, port, handoff_path, launch_url = _validate_gui_startup_record(parsed, daemon_root, mode=mode, step=step)
        _protect_launch_url(launch_url, url, handoff_path, protected)
        return GuiHostHandle(
            process=proc, url=url, port=port, handoff_path=handoff_path,
            launch_url=launch_url, root=daemon_root, group=group, extra_groups=tuple(extra_groups),
        )
    except BaseException:
        _terminate_process_group(proc, group=group, extra_groups=extra_groups, wait_seconds=5.0)
        raise


def stop_gui_host(handle: GuiHostHandle | None, *, timeout: float = GUI_HOST_STOP_TIMEOUT_SECONDS) -> None:
    """Cleanly stop one runner-owned ``mobe gui --stdin-stop`` process and any owned descendants."""

    if handle is None:
        return
    proc = handle.process
    try:
        if proc.poll() is None:
            try:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.write("\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
        _terminate_process_group(proc, group=handle.group, extra_groups=handle.extra_groups, wait_seconds=5.0)
    finally:
        _close_proc_pipes(proc)


def build_browser_stdin_payload(
    *,
    mode: str,
    authority_launch_url: str,
    joiner_launch_url: str,
    org_name: str,
    org_id: str,
    org_address: str,
    step: str = "agent-run-gui",
) -> dict[str, str]:
    """Construct the exact 6-key private JSON payload expected by staging-org-request.mjs."""

    if mode not in _ALLOWED_MODES:
        raise ScenarioFailure("invalid browser bridge mode", step=step, item="browser.stdin", code="GUI_MODE_INVALID")
    auth_url, auth_origin = _validate_loopback_http_url(authority_launch_url, None, require_grant=True, step=step, code="GUI_HOST_INVALID")
    join_url, join_origin = _validate_loopback_http_url(joiner_launch_url, None, require_grant=True, step=step, code="GUI_HOST_INVALID")
    if auth_origin == join_origin or auth_url == join_url:
        raise ScenarioFailure("authority and joiner launch URLs did not have distinct origins", step=step, item="browser.stdin", code="GUI_HOST_INVALID")
    if not isinstance(org_name, str) or not org_name or not is_canonical_uuid4(org_id) or not isinstance(org_address, str) or not org_address:
        raise ScenarioFailure("browser stdin org metadata invalid", step=step, item="browser.stdin", code="GUI_STDIN_INVALID")
    payload = {
        "mode": mode,
        "authorityLaunchUrl": auth_url,
        "joinerLaunchUrl": join_url,
        "orgName": org_name,
        "orgId": org_id,
        "orgAddress": org_address,
    }
    assert tuple(payload.keys()) == _STDIN_KEYS
    return payload


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = val
    return out


def _invalid_browser_report(segment: str, mode: str, exit_code: int) -> tuple[SegmentVerdict, dict[str, Any]]:
    return (
        SegmentVerdict(
            segment, "FAIL", step="agent-run-gui", item="browser.stdout",
            code="REGISTRY_OUTCOME_UNKNOWN", detail="browser-report-invalid",
            extra={"stopRun": True, "stopReason": "registry_outcome_unknown"},
        ),
        {
            "mode": mode, "verdict": "FAIL", "code": "REGISTRY_OUTCOME_UNKNOWN",
            "browserReportInvalid": True, "stopRun": True,
            "stopReason": "registry_outcome_unknown", "cleanupIncomplete": True,
            "exitCode": exit_code,
        },
    )


def parse_browser_stdout_report(
    stdout_text: str,
    *,
    segment: str,
    mode: str,
    protected: set[str],
    exit_code: int = 0,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """Parse strictly one zero-exit sanitized JSON line with no duplicate keys or null optionals."""

    if type(exit_code) is not int or exit_code != 0 or not isinstance(stdout_text, str):
        return _invalid_browser_report(segment, mode, exit_code if type(exit_code) is int else 1)
    single = stdout_text[:-2] if stdout_text.endswith("\r\n") else (stdout_text[:-1] if stdout_text.endswith("\n") else stdout_text)
    if not single or "\n" in single or "\r" in single or single.strip() != single:
        return _invalid_browser_report(segment, mode, exit_code)
    try:
        parsed = json.loads(single, object_pairs_hook=_unique_object_pairs)
    except (ValueError, json.JSONDecodeError):
        return _invalid_browser_report(segment, mode, exit_code)
    if (
        not isinstance(parsed, dict)
        or not (_REQUIRED_BRIDGE_KEYS <= set(parsed.keys()) <= _ALLOWED_BRIDGE_KEYS)
        or parsed["status"] not in _ALLOWED_STATUSES
        or type(parsed["addressMatches"]) is not bool
        or type(parsed["v1Rejected"]) is not bool
        or type(parsed["joinedExpectedOrg"]) is not bool
    ):
        return _invalid_browser_report(segment, mode, exit_code)

    status = str(parsed["status"])
    has_code = "code" in parsed
    has_stop = "stopReason" in parsed
    address_matches = bool(parsed["addressMatches"])
    v1_rejected = bool(parsed["v1Rejected"])
    joined_expected = bool(parsed["joinedExpectedOrg"])
    code = ""
    stop_reason: str | None = None
    if status == "PASS":
        if has_code or has_stop or not (address_matches and v1_rejected and joined_expected):
            return _invalid_browser_report(segment, mode, exit_code)
    elif status == "BLOCKED":
        if not has_code or has_stop or type(parsed["code"]) is not str or parsed["code"] not in _ALLOWED_BROWSER_BLOCKED_CODES:
            return _invalid_browser_report(segment, mode, exit_code)
        code = parsed["code"]
    else:
        if not has_code or type(parsed["code"]) is not str or parsed["code"] not in _ALLOWED_BROWSER_FAIL_CODES:
            return _invalid_browser_report(segment, mode, exit_code)
        code = parsed["code"]
        if code == "GUI_ACCEPTANCE_FAILED":
            if has_stop:
                return _invalid_browser_report(segment, mode, exit_code)
        elif code == "ORG_REGISTRY_UNAVAILABLE":
            if has_stop and parsed["stopReason"] != "registry_unavailable":
                return _invalid_browser_report(segment, mode, exit_code)
            stop_reason = "registry_unavailable"
        else:
            if has_stop and parsed["stopReason"] != "registry_outcome_unknown":
                return _invalid_browser_report(segment, mode, exit_code)
            stop_reason = "registry_outcome_unknown"

    extra = {"stopRun": True, "stopReason": stop_reason} if stop_reason is not None else {}
    ev: dict[str, Any] = {
        "mode": mode, "verdict": status, "addressMatches": address_matches,
        "v1Rejected": v1_rejected, "joinedExpectedOrg": joined_expected, "exitCode": exit_code,
    }
    if code:
        ev["code"] = code
    if stop_reason is not None:
        ev["stopRun"] = True
        ev["stopReason"] = stop_reason
        ev["cleanupIncomplete"] = True
    verdict = SegmentVerdict(
        segment, status, step="agent-run-gui" if status != "PASS" else "",
        item=f"gui.{mode}" if status != "PASS" else "", code=code if status != "PASS" else "",
        detail=f"mode={mode}" if status == "PASS" else "", extra=extra,
    )
    return verdict, redact_structure(ev, protected)


def _probe_chromium_pid_file(
    pid_file: Path,
    tmp_dir: Path,
) -> tuple[str, int | None, str | None, int | None, int | None] | None:
    try:
        st = os.lstat(pid_file)
    except FileNotFoundError:
        return None
    except OSError:
        return ("invalid-file", None, None, None, None)
    try:
        resolved = pid_file.resolve(strict=True)
        resolved_tmp = tmp_dir.resolve(strict=True)
    except OSError:
        return ("invalid-file", None, None, None, None)
    if (
        stat.S_ISLNK(st.st_mode)
        or not stat.S_ISREG(st.st_mode)
        or stat.S_IMODE(st.st_mode) != 0o600
        or (hasattr(os, "geteuid") and st.st_uid != os.geteuid())
        or resolved.name != "chromium.pid"
        or not resolved.is_relative_to(resolved_tmp)
    ):
        return ("invalid-file", None, None, None, None)
    try:
        raw = resolved.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ("invalid-file", None, None, None, None)
    if not raw:
        return None
    pid_int = _parse_pid_text(raw)
    if pid_int is None:
        return ("invalid-pid", None, None, None, None)
    return (
        "pid",
        pid_int,
        process_birth_identity(pid_int),
        _safe_getpgid(pid_int),
        _process_ppid(pid_int),
    )


def _classify_chromium_probe(
    snap: tuple[str, int | None, str | None, int | None, int | None] | None,
    node_pid: int,
) -> tuple[TrackedProcessGroup | None, tuple[int, str] | None, bool]:
    if snap is None:
        return None, None, False
    kind, pid_int, birth, pgid, ppid = snap
    if kind != "pid" or pid_int is None or birth is None:
        return None, None, True
    if pgid == pid_int and ppid == node_pid:
        return TrackedProcessGroup(pgid=pid_int, leader_pid=pid_int, birth=birth), None, False
    if pgid == node_pid:
        return None, (pid_int, birth), False
    return None, None, True


def invoke_browser_acceptance(
    script_path: Path,
    *,
    segment: str,
    stdin_payload: Mapping[str, str],
    browser_root: Path,
    protected: set[str],
    timeout: float = BROWSER_RUN_TIMEOUT_SECONDS,
    command_prefix: Sequence[str] | None = None,
    base_env: Mapping[str, str] | None = None,
    default_tracker: RunDefaultTracker | None = None,
    report_parser: Callable[..., tuple[SegmentVerdict, dict[str, Any]]] = parse_browser_stdout_report,
    require_chromium_pid: bool = False,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """Run a browser probe with private stdin and detached Chromium custody."""

    mode = str(stdin_payload.get("mode", "build"))
    prefix = tuple(command_prefix) if command_prefix is not None else ("node",)
    if not script_path.is_file() or (prefix == ("node",) and shutil.which("node") is None):
        return (
            SegmentVerdict(segment, "BLOCKED", step="precondition", item="browser-runner", code="BROWSER_RUNNER_UNAVAILABLE", detail=f"mode={mode}"),
            {"mode": mode, "verdict": "BLOCKED", "code": "BROWSER_RUNNER_UNAVAILABLE"},
        )
    env = build_browser_child_env(browser_root, base_env=base_env)
    tmp_dir = Path(env["TMPDIR"])
    pid_file = tmp_dir / "chromium.pid"
    try:
        pid_file.unlink()
    except OSError:
        pass
    payload_text = json.dumps(dict(stdin_payload), separators=(",", ":"))
    if report_parser is not parse_browser_stdout_report:
        payload_text += "\n"
    try:
        proc = subprocess.Popen(
            [*prefix, str(script_path)],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
    except OSError:
        return (
            SegmentVerdict(segment, "BLOCKED", step="precondition", item="browser-runner", code="BROWSER_RUNNER_UNAVAILABLE", detail=f"mode={mode}"),
            {"mode": mode, "verdict": "BLOCKED", "code": "BROWSER_RUNNER_UNAVAILABLE"},
        )
    node_group = capture_process_group(proc)
    observed: list[tuple[str, int | None, str | None, int | None, int | None]] = []
    stop_event = threading.Event()

    def _watch_chromium_pid() -> None:
        while not stop_event.is_set():
            snap = _probe_chromium_pid_file(pid_file, tmp_dir)
            if snap is not None:
                observed.append(snap)
                return
            stop_event.wait(0.01)

    watcher = threading.Thread(target=_watch_chromium_pid, daemon=True)
    watcher.start()
    timed_out = False
    stdout_text = ""
    teardown_incomplete = False
    try:
        try:
            stdout_text, _ = proc.communicate(input=payload_text, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        stop_event.set()
        watcher.join(timeout=2.0)
        final_snap = observed[-1] if observed else _probe_chromium_pid_file(pid_file, tmp_dir)
        chromium_group, chromium_same_pgid, chromium_unverified = _classify_chromium_probe(final_snap, proc.pid)
        if not timed_out and proc.poll() == 0 and chromium_group is not None:
            _wait_group_dead(chromium_group, timeout=_BROWSER_NORMAL_CLOSE_GRACE_SECONDS)
        extra_groups = (chromium_group,) if chromium_group is not None else ()
        _terminate_process_group(proc, group=node_group, extra_groups=extra_groups, wait_seconds=5.0)
        node_survived = _group_has_live_members(node_group.pgid)
        chromium_survived = chromium_group is not None and _group_has_live_members(chromium_group.pgid)
        same_pgid_survived = (
            chromium_same_pgid is not None
            and process_birth_identity(chromium_same_pgid[0]) == chromium_same_pgid[1]
        )
        teardown_incomplete = chromium_unverified or node_survived or chromium_survived or same_pgid_survived

    if timed_out:
        if default_tracker is not None:
            default_tracker.record_fatal()
        ev_to: dict[str, Any] = {
            "mode": mode, "verdict": "FAIL", "code": "REGISTRY_OUTCOME_UNKNOWN",
            "browserTimeout": True, "stopRun": True,
            "stopReason": "registry_outcome_unknown", "cleanupIncomplete": True,
        }
        if teardown_incomplete:
            ev_to["browserTeardownIncomplete"] = True
        return (
            SegmentVerdict(
                segment, "FAIL", step="agent-run-gui", item="browser-runner",
                code="REGISTRY_OUTCOME_UNKNOWN", detail="browser-timeout",
                extra={"stopRun": True, "stopReason": "registry_outcome_unknown"},
            ),
            ev_to,
        )

    verdict, ev = report_parser(
        stdout_text, segment=segment, mode=mode, protected=protected,
        exit_code=proc.returncode if proc.returncode is not None else 1,
    )
    if teardown_incomplete or (require_chromium_pid and verdict.status == "PASS" and final_snap is None):
        ev["browserTeardownIncomplete"] = True
        ev["cleanupIncomplete"] = True
        if verdict.extra.get("stopReason") == "registry_unavailable":
            verdict = SegmentVerdict(
                segment, "FAIL", step=verdict.step or "agent-run-gui", item=verdict.item or f"gui.{mode}",
                code=verdict.code or "ORG_REGISTRY_UNAVAILABLE", detail=verdict.detail,
                extra={"stopRun": True, "stopReason": "registry_unavailable"},
            )
        else:
            ev.update(
                {
                    "verdict": "FAIL", "code": "REGISTRY_OUTCOME_UNKNOWN",
                    "stopRun": True, "stopReason": "registry_outcome_unknown",
                }
            )
            verdict = SegmentVerdict(
                segment, "FAIL", step="agent-run-gui", item="browser.teardown",
                code="REGISTRY_OUTCOME_UNKNOWN", detail="browser-teardown-incomplete",
                extra={"stopRun": True, "stopReason": "registry_outcome_unknown"},
            )
    if verdict.extra.get("stopRun") is True and default_tracker is not None:
        default_tracker.record_fatal()
    return verdict, redact_structure(ev, protected)
