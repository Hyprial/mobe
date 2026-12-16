#!/usr/bin/env python3
# Decision record (KP-428, in-process autoupdate script wheel channel retargeting):
# - Replace the retired Git-tag upgrade and commit-receipt checks with the
#   supported install.sh + MOBE_DL_BASE SHA256SUMS wheel channel using the
#   shared _runner_shared/wheel_channel.py helper.
# - Preserve daemon-owned scheduling, idle-gated autoRestart, log-only notice
#   (R2, no notification field), restricted-PATH absolute-command worker
#   recovery (codex:path-probe), PATH digest inheritance across restart, and
#   isolated tool/home/env boundaries without bypassing live service isolation.
# - Start the isolated daemon with --no-service so the runner never installs
#   per-user launchd/systemd units. Under an isolated HOME that does not match
#   the OS account home (KP-237), classify the exact service-account-home-mismatch
#   refusal in autoupdate-apply.log as BLOCKED, restart the daemon cleanly under
#   its epoch to verify reconcile_serving_restart settlement and worker/PATH
#   recovery, and report RESULT BLOCKED (exit 2) rather than PASS.
# - Derive loopback addresses and mandatory NO_PROXY entries from shared
#   repository helpers rather than literal hostnames or IPs.
"""Isolated acceptance for daemon-owned autoupdate scheduling."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import (
    E2E_TEST_OWNER,
    free_tcp_endpoint,
    paired_user_id,
    refuse_unisolatable_daemon,
    sanitized_env,
)
from _diagnostic_text import clip, one_line
from _runner_shared.ps import ps_from_env
from _runner_shared.wheel_channel import (
    LoopbackWheelChannel,
    build_channel_wheels,
    loopback_host as loopback_host,
    run as run_command,
)
from mobe.core.app.configuration.daemon_proxy.policy import resolve as resolve_proxy

ROOT = Path(__file__).resolve().parents[2]
INSTALL_SCRIPT = ROOT / "install.sh"
FAKE_CODEX = ROOT / "tests" / "fixtures" / "harnesses" / "fake_codex_app_server.py"
INITIAL_VERSION = "0.4.2.dev98"
UPGRADED_VERSION = "0.4.2.dev99"
DEFAULT_TRACK = "stable"
OWNER = E2E_TEST_OWNER
NODE = "e2e-inprocess-autoupdate"
ISOLATION_SUPERVISION_REASON = "service-account-home-mismatch"
LAST_RUN_FILENAME = "autoupdate-last.json"
PENDING_RESTART_FILENAME = "autoupdate-pending-restart.json"
APPLY_LOG_FILENAME = "autoupdate-apply.log"
LEAKED_ENV_KEYS: tuple[str, ...] = (
    "MOBE_HOME",
    "HARNESS_STATE_DIR",
    "HARNESS_E2E_HOME",
    "HARNESS_SOCKET_PATH",
    "HARNESS_CONFIG",
    "PYTHONPATH",
    "MOBE_TAILCAT_BINARY",
    "MOBE_BUILD_SKIP_NATIVE",
    "MOBE_BUILD_ALLOW_GLIBC_RAISE",
    "MOBE_TAILCAT_ALLOW_MISSING",
    "MOBE_BUILD_SOURCE_REMOTE",
    "MOBE_TRACK",
    "MOBE_DL_BASE",
    "MOBE_PROXY",
    "MOBE_USER_ID",
    "MOBE_ZENOH_CONNECT",
    "MOBE_AUTOUPDATE_IN_PROCESS_CHILD",
    "MOBE_AUTOUPDATE_TRIGGER",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_BIN_HOME",
    "UV_INSTALL_DIR",
)


def loopback_no_proxy(existing: str | None = None) -> str:
    """Merge shared mandatory loopback NO_PROXY entries with any ambient value."""

    mandatory = resolve_proxy("off", None, (), environ={}, system=lambda: {}).no_proxy
    entries = [item.strip() for item in (existing or "").split(",") if item.strip()]
    for entry in mandatory:
        if entry not in entries:
            entries.append(entry)
    return ",".join(entries)


def run(
    *command: str | Path,
    env: dict[str, str],
    cwd: Path | None = None,
    timeout: float = 300.0,
) -> str:
    rendered = [str(item) for item in command]
    completed = subprocess.run(
        rendered,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"command failed ({completed.returncode}): {' '.join(rendered)}\n"
            f"{completed.stdout[-4000:]}"
        )
    return completed.stdout


def mobe(executable: Path, args: list[str], env: dict[str, str]) -> dict[str, Any]:
    output = run(executable, *args, env=env)
    for line in reversed([item for item in output.splitlines() if item.strip()]):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise AssertionError(f"mobe {' '.join(args)} emitted no JSON object: {output[-2000:]}")


def check_install_prerequisites() -> dict[str, str]:
    """Verify required executables, install.sh, and fake Codex fixture exist."""

    resolved: dict[str, str] = {}
    for binary in ("uv", "git", "curl", "sh"):
        found = shutil.which(binary)
        if found is None:
            raise AssertionError(f"required executable is missing: {binary}")
        resolved[binary] = found
    if shutil.which("sha256sum") is None and shutil.which("shasum") is None:
        raise AssertionError("required executable is missing: sha256sum or shasum")
    if not INSTALL_SCRIPT.is_file():
        raise AssertionError(f"install script is missing: {INSTALL_SCRIPT}")
    if not FAKE_CODEX.is_file():
        raise AssertionError(f"fake codex fixture is missing: {FAKE_CODEX}")
    return resolved


def build_isolated_environment(
    root: Path,
    *,
    uv: str,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Prepare isolated directories and environment for the autoupdate runner."""

    home = root / "home"
    xdg_config = home / ".config"
    mobe_home = home / ".mobe"
    state = mobe_home / "state"
    tool_dir = root / "tools"
    bin_dir = root / "bin"
    cache_dir = root / "cache"
    tmp_dir = root / "tmp"
    py_bin = Path(sys.executable).resolve().parent
    for directory in (home, xdg_config, tool_dir, bin_dir, cache_dir, tmp_dir):
        directory.mkdir(parents=True, exist_ok=True)
    mobe_home.mkdir(mode=0o700, exist_ok=True)
    state.mkdir(mode=0o700, exist_ok=True)
    environment = sanitized_env(dict(os.environ if base_env is None else base_env))
    for leak in (*LEAKED_ENV_KEYS, "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV", "PYTHONHOME"):
        environment.pop(leak, None)
    for key in tuple(environment):
        if key.startswith(("GIT_", "XDG_")):
            environment.pop(key)
    no_proxy = loopback_no_proxy(environment.get("NO_PROXY") or environment.get("no_proxy"))
    path_parts = [
        str(bin_dir),
        str(py_bin),
        str(Path(uv).resolve().parent),
        environment.get("PATH", ""),
    ]
    environment.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg_config),
            "TMPDIR": str(tmp_dir),
            "MOBE_HOME": str(mobe_home),
            "HARNESS_STATE_DIR": str(state),
            "MOBE_OWNER": OWNER,
            "MOBE_USER_ID": paired_user_id(OWNER),
            "MOBE_NODE_ID": NODE,
            "MOBE_SERVICE_AUTOINSTALL": "0",
            "MOBE_PEER_DISCOVERY": "0",
            "MOBE_NETWORK_ISOLATED": "1",
            "MOBE_ZENOH_LISTEN": free_tcp_endpoint(),
            "UV_NO_CONFIG": "1",
            "UV_TOOL_DIR": str(tool_dir),
            "UV_TOOL_BIN_DIR": str(bin_dir),
            "UV_CACHE_DIR": str(cache_dir),
            "UV_LINK_MODE": "copy",
            "UV_NO_PROGRESS": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "GIT_CONFIG_NOSYSTEM": "1",
            "NO_PROXY": no_proxy,
            "no_proxy": no_proxy,
            "PATH": os.pathsep.join(part for part in path_parts if part),
        }
    )
    return environment


def build_restricted_path(*, bin_dir: Path, py_bin: Path, uv: str) -> str:
    """Build a minimal PATH that excludes the fake Codex fixture directory."""

    return os.pathsep.join(
        dict.fromkeys(
            (
                str(bin_dir),
                str(py_bin),
                str(Path(uv).resolve().parent),
                "/usr/bin",
                "/bin",
            )
        )
    )


def write_path_probe_desired_state(state_dir: Path, tool_python: Path) -> Path:
    """Seed desired-state.json.v1 with an absolute-command headless Codex probe."""

    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = state_dir / "desired-state.json.v1"
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "asMailbox": False,
                "providers": [
                    {
                        "provider": "codex",
                        "name": "path-probe",
                        "headless": True,
                        "command": [str(tool_python), str(FAKE_CODEX)],
                    }
                ],
                "interactiveSessions": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def daemon_identity(payload: dict[str, Any]) -> dict[str, Any]:
    daemon = payload.get("daemon")
    if isinstance(daemon, dict) and daemon:
        return daemon
    return payload


def connector(status: dict[str, Any]) -> dict[str, Any]:
    rows = status.get("connectors")
    if not isinstance(rows, list):
        raise AssertionError(f"ps omitted connectors: {status}")
    for row in rows:
        if isinstance(row, dict) and row.get("id") == "codex:path-probe":
            return row
    raise AssertionError(f"ps omitted codex:path-probe: {rows}")


def wait_for_connector(
    env: Mapping[str, str],
    *,
    timeout: float = 60.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Wait until ps reports codex:path-probe running after daemon startup."""

    deadline = time.monotonic() + timeout
    last_status: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        try:
            status = ps_from_env(env)
            last_status = status
            row = connector(status)
            if row.get("running") is True:
                return status, row
        except (AssertionError, OSError):
            pass
        time.sleep(0.2)
    raise AssertionError(f"absolute Codex command was not ready: {last_status}")


def assert_worker_recovered(
    row: Mapping[str, Any],
    *,
    old_connector_pid: object,
) -> None:
    """Assert codex:path-probe restarted cleanly without PATH lookup ENOENT."""

    if (
        row.get("running") is not True
        or row.get("pid") == old_connector_pid
        or "ENOENT" in str(row.get("lastError") or "")
    ):
        raise AssertionError(f"restricted-PATH Codex did not recover cleanly: {row}")


def assert_scheduler_inherited_path(
    upgrade_status: Mapping[str, Any],
    *,
    track: str,
    expected_version: str,
    expected_path_digest: object,
) -> None:
    """Assert the restarted daemon kept its script track, version, and PATH."""

    scheduler = upgrade_status.get("scheduler")
    if (
        upgrade_status.get("installKind") != "script"
        or upgrade_status.get("track") != track
        or upgrade_status.get("currentVersion") != expected_version
        or upgrade_status.get("restartRequired") is not False
        or not isinstance(scheduler, dict)
        or scheduler.get("running") is not True
        or scheduler.get("environmentPathDigest") != expected_path_digest
    ):
        raise AssertionError(
            "new daemon did not preserve script upgrade status or PATH digest: "
            f"expected_version={expected_version} expected_digest={expected_path_digest} "
            f"status={upgrade_status}"
        )


def apply_log_isolation_block(
    apply_log_path: Path,
    *,
    old_pid: int,
    old_epoch: str,
    old_version: str,
) -> dict[str, Any] | None:
    """Return failure data strictly for the KP-237 isolated-HOME refusal."""

    if not apply_log_path.is_file():
        return None
    raw = apply_log_path.read_text(encoding="utf-8", errors="replace")
    payload: dict[str, Any] | None = None
    for line in reversed([item.strip() for item in raw.splitlines() if item.strip()]):
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            payload = parsed
            break
    if payload is None or payload.get("ok") is True:
        return None
    data = payload.get("data")
    restart = data.get("restart") if isinstance(data, dict) else None
    expected_before = {"pid": old_pid, "epoch": old_epoch, "version": old_version}
    if (
        payload.get("code") != "UPGRADE_RESTART_FAILED"
        or not isinstance(data, dict)
        or data.get("upgradeCompleted") is not True
        or data.get("upgraded") is not True
        or not isinstance(restart, dict)
        or restart.get("attempted") is not True
        or restart.get("restarted") is not False
        or restart.get("supervision") != "lost"
        or restart.get("supervisionReason") != ISOLATION_SUPERVISION_REASON
        or "after" in restart
        or restart.get("before") != expected_before
    ):
        raise AssertionError(f"daemon upgrade apply failed unexpectedly: {payload}")
    return data


def assert_last_run_installed(
    record: Mapping[str, Any],
    *,
    track: str,
    version: str,
    sha256: str,
) -> None:
    """Assert autoupdate-last.json recorded the wheel install and idle apply."""

    auto_restart = record.get("autoRestart")
    if (
        record.get("ok") is not True
        or record.get("track") != track
        or record.get("resolvedVersion") != version
        or record.get("resolvedSha256") != sha256.lower()
        or record.get("wheelInstalled") is not True
        or "notification" in record
        or not isinstance(auto_restart, dict)
        or auto_restart.get("scheduled") is not True
        or auto_restart.get("via") != "mobe daemon upgrade apply"
    ):
        raise AssertionError(f"last-run did not record expected wheel install: {record}")


def assert_last_run_settled(
    record: Mapping[str, Any],
    *,
    track: str,
    version: str,
    sha256: str,
    new_pid: int,
    new_epoch: str,
) -> None:
    """Assert autoupdate-last.json settled cleanly onto the upgraded daemon."""

    assert_last_run_installed(record, track=track, version=version, sha256=sha256)
    restart = record.get("restart")
    after = restart.get("after") if isinstance(restart, dict) else None
    confirmation = record.get("restartConfirmation")
    if (
        record.get("upgraded") is not True
        or record.get("restartRequired") is not False
        or not isinstance(restart, dict)
        or restart.get("restarted") is not True
        or restart.get("awaitingConfirmation") is True
        or not isinstance(after, dict)
        or after.get("pid") != new_pid
        or after.get("epoch") != new_epoch
        or after.get("version") != version
        or not isinstance(confirmation, dict)
        or confirmation.get("newPid") != new_pid
        or confirmation.get("newEpoch") != new_epoch
    ):
        raise AssertionError(f"last-run did not settle onto the upgraded daemon: {record}")


def _read_json_object(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def main() -> int:
    tools = check_install_prerequisites()
    uv = tools["uv"]

    with tempfile.TemporaryDirectory(prefix="mobe-au-e2e-") as raw_root:
        root = Path(raw_root)
        home = root / "home"
        mobe_home = home / ".mobe"
        state = mobe_home / "state"
        tool_dir = root / "tools"
        bin_dir = root / "bin"
        py_bin = Path(sys.executable).resolve().parent

        environment = build_isolated_environment(root, uv=uv)
        refused = refuse_unisolatable_daemon("inprocess-autoupdate", environment)
        if refused is not None:
            return refused

        prebuilt = os.environ.get("MOBE_TAILCAT_BINARY", "")
        if not Path(prebuilt).is_file() or not os.access(prebuilt, os.X_OK):
            print(
                "RESULT BLOCKED inprocess-autoupdate needs MOBE_TAILCAT_BINARY "
                "(an executable mobe-tailcat) for the wheel build hook"
            )
            return 2
        environment["MOBE_TAILCAT_PREBUILT"] = str(Path(prebuilt).resolve())

        (initial_path, _initial_sha), (upgraded_path, upgraded_sha) = build_channel_wheels(
            ROOT, INITIAL_VERSION, UPGRADED_VERSION, root, uv, environment
        )
        executable = bin_dir / "mobe"
        installed = False
        daemon_pid: int | None = None

        with LoopbackWheelChannel() as channel:
            environment["MOBE_DL_BASE"] = channel.base_url
            channel.publish(DEFAULT_TRACK, initial_path)
            try:
                run_command(
                    tools["sh"],
                    INSTALL_SCRIPT,
                    env={**environment, "MOBE_TRACK": DEFAULT_TRACK},
                )
                installed = True
                if not executable.is_file() or not os.access(executable, os.X_OK):
                    raise AssertionError("install.sh did not create an executable mobe")
                tool_python = tool_dir / "mobe" / "bin" / "python"
                if not tool_python.exists():
                    raise AssertionError("isolated uv tool Python is missing")

                track_source = f"{channel.base_url}/wheel/{DEFAULT_TRACK}"
                initial_version = mobe(executable, ["version", "--json"], environment)
                if (
                    initial_version.get("packageVersion") != INITIAL_VERSION
                    or initial_version.get("installKind") != "script"
                    or initial_version.get("track") != DEFAULT_TRACK
                    or initial_version.get("persistentUpdateSource") != track_source
                ):
                    raise AssertionError(f"unexpected initial version: {initial_version}")

                environment["PATH"] = build_restricted_path(
                    bin_dir=bin_dir, py_bin=py_bin, uv=uv
                )
                write_path_probe_desired_state(state, tool_python)

                endpoint = environment["MOBE_ZENOH_LISTEN"]
                started = mobe(
                    executable,
                    ["init", "--no-service", "--listen", endpoint, "--connect", "", "--json"],
                    environment,
                )
                daemon = daemon_identity(started)
                if daemon.get("running") is not True:
                    raise AssertionError(f"old daemon failed to start: {started}")
                daemon_pid = int(daemon["pid"])
                old_epoch = str(daemon.get("epoch") or "")
                if not old_epoch:
                    raise AssertionError(f"old daemon omitted epoch: {started}")

                _old_status, old_connector = wait_for_connector(environment)
                old_connector_pid = old_connector.get("pid")

                old_upgrade_status = mobe(
                    executable,
                    ["daemon", "upgrade", "status", "--json"],
                    environment,
                )
                old_scheduler = old_upgrade_status.get("scheduler")
                if (
                    old_upgrade_status.get("installKind") != "script"
                    or old_upgrade_status.get("track") != DEFAULT_TRACK
                    or not isinstance(old_scheduler, dict)
                    or old_scheduler.get("running") is not True
                ):
                    raise AssertionError(
                        f"daemon scheduler is not running on script channel: {old_upgrade_status}"
                    )
                old_path_digest = old_scheduler.get("environmentPathDigest")
                if not isinstance(old_path_digest, str) or len(old_path_digest) != 64:
                    raise AssertionError(f"scheduler omitted PATH digest: {old_scheduler}")

                channel.publish(DEFAULT_TRACK, upgraded_path)
                configured = mobe(
                    executable,
                    ["config", "set", "autoUpgrade", "true", "--json"],
                    environment,
                )
                if configured.get("ok") is not True or configured.get("value") is not True:
                    raise AssertionError(f"autoUpgrade opt-in failed: {configured}")
                triggered = mobe(
                    executable,
                    ["daemon", "upgrade", "run", "--json"],
                    environment,
                )
                if triggered.get("ok") is not True or triggered.get("triggered") is not True:
                    raise AssertionError(f"daemon scheduler rejected trigger: {triggered}")

                last_run_path = state / LAST_RUN_FILENAME
                pending_path = state / PENDING_RESTART_FILENAME
                apply_log_path = state / APPLY_LOG_FILENAME
                deadline = time.monotonic() + 240.0
                final_record: dict[str, Any] | None = None
                new_status: dict[str, Any] | None = None
                restart_blocked: dict[str, Any] | None = None

                while time.monotonic() < deadline:
                    candidate = _read_json_object(last_run_path)
                    if candidate is not None and candidate.get("ok") is False:
                        raise AssertionError(f"autoupdate run failed: {candidate}")
                    isolation_block = apply_log_isolation_block(
                        apply_log_path,
                        old_pid=daemon_pid,
                        old_epoch=old_epoch,
                        old_version=INITIAL_VERSION,
                    )
                    if (
                        isolation_block is not None
                        and candidate is not None
                        and isinstance(candidate.get("autoRestart"), dict)
                        and candidate["autoRestart"].get("scheduled") is True
                    ):
                        assert_last_run_installed(
                            candidate,
                            track=DEFAULT_TRACK,
                            version=UPGRADED_VERSION,
                            sha256=upgraded_sha,
                        )
                        if not pending_path.is_file():
                            raise AssertionError("pending restart marker disappeared after isolated refusal")
                        untouched = ps_from_env(environment).get("daemon")
                        if (
                            not isinstance(untouched, dict)
                            or untouched.get("pid") != daemon_pid
                            or untouched.get("epoch") != old_epoch
                        ):
                            raise AssertionError(f"old daemon changed despite refused restart: {untouched}")
                        mobe(
                            executable,
                            ["daemon", "stop", "--json", "--expected-epoch", old_epoch],
                            environment,
                        )
                        daemon_pid = None
                        restarted = mobe(
                            executable,
                            ["daemon", "start", "--json"],
                            environment,
                        )
                        restarted_daemon = daemon_identity(restarted)
                        if restarted_daemon.get("running") is not True:
                            raise AssertionError(f"runner daemon restart failed: {restarted}")
                        daemon_pid = int(restarted_daemon["pid"])
                        restart_blocked = isolation_block
                        break
                    try:
                        candidate_status = ps_from_env(environment)
                    except (AssertionError, OSError):
                        candidate_status = None
                    candidate_daemon = (
                        candidate_status.get("daemon")
                        if isinstance(candidate_status, dict)
                        else None
                    )
                    if (
                        candidate is not None
                        and candidate.get("ok") is True
                        and candidate.get("upgraded") is True
                        and candidate.get("restartRequired") is False
                        and not pending_path.exists()
                        and isinstance(candidate_daemon, dict)
                        and candidate_daemon.get("running") is True
                        and candidate_daemon.get("pid") != daemon_pid
                        and candidate_daemon.get("epoch") != old_epoch
                        and candidate_daemon.get("version") == UPGRADED_VERSION
                    ):
                        final_record = candidate
                        new_status = candidate_status
                        break
                    time.sleep(0.2)

                if restart_blocked is not None:
                    settle_deadline = time.monotonic() + 60.0
                    while time.monotonic() < settle_deadline:
                        candidate = _read_json_object(last_run_path)
                        try:
                            candidate_status = ps_from_env(environment)
                        except (AssertionError, OSError):
                            candidate_status = None
                        candidate_daemon = (
                            candidate_status.get("daemon")
                            if isinstance(candidate_status, dict)
                            else None
                        )
                        if (
                            candidate is not None
                            and candidate.get("ok") is True
                            and candidate.get("upgraded") is True
                            and candidate.get("restartRequired") is False
                            and not pending_path.exists()
                            and isinstance(candidate_daemon, dict)
                            and candidate_daemon.get("running") is True
                            and candidate_daemon.get("epoch") != old_epoch
                            and candidate_daemon.get("version") == UPGRADED_VERSION
                        ):
                            final_record = candidate
                            new_status = candidate_status
                            break
                        time.sleep(0.2)

                if final_record is None or new_status is None:
                    raise AssertionError(
                        f"upgrade/restart did not converge: last={final_record} status={new_status}"
                    )

                new_daemon = new_status.get("daemon")
                if not isinstance(new_daemon, dict):
                    raise AssertionError(f"upgraded ps omitted daemon: {new_status}")
                new_pid = int(new_daemon["pid"])
                new_epoch = str(new_daemon.get("epoch") or "")
                daemon_pid = new_pid

                assert_last_run_settled(
                    final_record,
                    track=DEFAULT_TRACK,
                    version=UPGRADED_VERSION,
                    sha256=upgraded_sha,
                    new_pid=new_pid,
                    new_epoch=new_epoch,
                )
                if pending_path.exists():
                    raise AssertionError(f"pending restart file remained after convergence: {pending_path}")

                logged = mobe(
                    executable, ["log", "--component", "autoupdate", "--json"], environment
                ).get("entries")
                if not isinstance(logged, list) or not any(
                    isinstance(entry, dict) and entry.get("event") == "autoupdate.run.started"
                    for entry in logged
                ):
                    raise AssertionError(f"daemon log omitted autoupdate.run.started: {logged}")

                _settled_status, new_connector = wait_for_connector(environment)
                assert_worker_recovered(new_connector, old_connector_pid=old_connector_pid)

                new_upgrade_status = mobe(
                    executable,
                    ["daemon", "upgrade", "status", "--json"],
                    environment,
                )
                assert_scheduler_inherited_path(
                    new_upgrade_status,
                    track=DEFAULT_TRACK,
                    expected_version=UPGRADED_VERSION,
                    expected_path_digest=old_path_digest,
                )

                observed = mobe(executable, ["version", "--json"], environment)
                if (
                    observed.get("packageVersion") != UPGRADED_VERSION
                    or observed.get("installKind") != "script"
                    or observed.get("track") != DEFAULT_TRACK
                    or observed.get("persistentUpdateSource") != track_source
                ):
                    raise AssertionError(f"new daemon tool version is wrong: {observed}")

                if restart_blocked is not None:
                    print(
                        "RESULT BLOCKED inprocess-autoupdate "
                        f"reason={ISOLATION_SUPERVISION_REASON} "
                        f"version={INITIAL_VERSION}->{UPGRADED_VERSION} "
                        "channel=script-wheel notice=log-only "
                        "restart=runner-restarted-reconciled "
                        "path=inherited codex=absolute-command-ready"
                    )
                    return 2

                print(
                    "RESULT PASS inprocess-autoupdate "
                    f"version={INITIAL_VERSION}->{UPGRADED_VERSION} "
                    "channel=script-wheel notice=log-only restart=fresh-pid "
                    "path=inherited codex=absolute-command-ready"
                )
                return 0
            finally:
                if executable.exists() and daemon_pid is not None:
                    active = ps_from_env(environment).get("daemon", {})
                    epoch = active.get("epoch")
                    if not epoch:
                        raise AssertionError("missing isolated daemon epoch at teardown")
                    mobe(executable, ["daemon", "stop", "--json", "--expected-epoch", epoch], environment)
                if installed:
                    run(uv, "tool", "uninstall", "mobe", env=environment)


if __name__ == "__main__":
    try:
        exit_code = main()
    except (AssertionError, OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        clean = one_line(error)
        clean = clip(clean)
        print(
            "RESULT FAIL inprocess-autoupdate "
            f"errorType={type(error).__name__} error={clean}",
            flush=True,
        )
        exit_code = 1
    raise SystemExit(exit_code)
