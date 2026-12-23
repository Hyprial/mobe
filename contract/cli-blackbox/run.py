#!/usr/bin/env python3
# Decision (2026-12-07, KP-185): since Z-4 (contract/cli/README.md, "Implicit
# daemon start") a business command starts the daemon once when its socket
# cannot be reached. The isolated environment therefore sets
# MOBE_DAEMON_AUTOSTART=0, the documented opt-out that keeps the CLI's output
# identical to a CLI without implicit start, so the send/ack/targets checks
# exercise a daemon that is not running and the suite never starts one by
# accident. tests/conftest.py and contract/e2e/_gui_browser set the same opt-out.
# One check drops the opt-out on purpose: on a home with no node-id file the
# implicit start must fail before spawning anything, with NODE_ID_NOT_CONFIGURED
# and data.path (docs/design/node-id-from-home-file-2026-11-20.md). It runs only
# when the isolated home has no node-id, so it cannot start a daemon.
# The isolated environment drops an inherited MOBE_NODE_ID (t26z,
# 2026-12-08): the isolated home's node id is only the node-id file this
# runner controls. A caller that exported one made the no-node-id check
# start a real isolated daemon and fail.
# Decision (2026-12-07, live checks after R7 and the node-id design):
# - The live checks run against a daemon the runner starts in its own
#   temporary home. Since 2026-11-20 init refuses a home with no node-id file,
#   so ensure_daemon writes the same synthetic node-id sentinel logout_check
#   uses; it runs after the no-node-id implicit start check.
# - R7 retired ps. daemon status --json carries only ok and the daemon portion,
#   so the live status check asserts that portion only. Forwarding, zenoh,
#   connector restore and status refresh have no CLI surface now; they are
#   covered by contract/daemon-lifecycle and contract/daemon-request, and the
#   live refresh check, which still called ps, is gone.
# - KP-284: sealed doctor has four statuses (ok, warn, fail, unknown), summary
#   always counts all four, and the exit is 1 on any fail, else 10 on any
#   unknown, else 0; doctor.ok means exit 0. Every non-ok row, unknown
#   included, must carry an action (KP-285 tracks the product rows that lack
#   one).
"""Language-neutral black-box contract checks for an installed mobe CLI."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable

from logout_check import logout_contract


Json = dict[str, Any]
Check = tuple[str, Callable[[], None]]


class ContractFailure(AssertionError):
    pass


def resolve_mobe_executable(value: str, source: str) -> str:
    if not value:
        raise ContractFailure(f"{source} is empty; set it to an executable mobe CLI")

    candidate = Path(value)
    if candidate.parent != Path(".") or os.sep in value:
        if candidate.is_symlink() and not candidate.exists():
            raise ContractFailure(f"{source} does not exist (broken symlink): {value}")
        if not candidate.exists():
            raise ContractFailure(f"{source} does not exist: {value}")
        if not candidate.is_file():
            raise ContractFailure(f"{source} is not a file: {value}")
        if not os.access(candidate, os.X_OK):
            raise ContractFailure(f"{source} is not executable: {value}")
        return value

    resolved = shutil.which(value)
    if resolved is None:
        for directory in os.get_exec_path():
            existing = Path(directory) / value
            if existing.exists():
                if not existing.is_file():
                    raise ContractFailure(f"{source} is not a file: {existing}")
                raise ContractFailure(f"{source} is not executable: {existing}")
        raise ContractFailure(f"{source} was not found on PATH: {value}")
    if not Path(resolved).is_file():
        raise ContractFailure(f"{source} is not a file: {resolved}")
    if not os.access(resolved, os.X_OK):
        raise ContractFailure(f"{source} is not executable: {resolved}")
    return resolved


class Runner:
    def __init__(self, executable: str, timeout: float, doctor_schema: str) -> None:
        self.executable = executable
        self.timeout = timeout
        self.doctor_schema = doctor_schema
        self.last_returncode: int | None = None
        self._temporary = tempfile.TemporaryDirectory(prefix="mobe-cli-contract-")
        root = Path(self._temporary.name)
        self.isolated_home = root / "home"
        self.isolated_state = root / "state"
        self.npm_cache = root / "npm-cache"
        self.isolated_state.mkdir(parents=True)
        # Only `mobe init` may create a home in the product; the contract
        # runner creates its disposable home explicitly, like a fixture.
        self.isolated_home.mkdir(parents=True)

    def close(self) -> None:
        if (self.isolated_state / "daemon.sock").exists():
            try:
                self.invoke("daemon", "stop", "--json", isolated=True, exits=(0, 1))
            except (ContractFailure, OSError):
                pass
        self._temporary.cleanup()

    def ensure_daemon(self) -> None:
        node_id = self.isolated_home / "node-id"
        if not node_id.exists():
            node_id.write_text("d." + "c0" * 16 + "\n", encoding="utf-8")
        value = self.invoke("init", "--json", isolated=True)
        require(value.get("ok") is True, "managed daemon init.ok must be true")
        # init's readiness answer is the flat ping payload (running/pid/
        # phase), not the nested ps-shaped daemon object it once spread.
        daemon = value.get("daemon")
        require(
            value.get("running") is True
            or (isinstance(daemon, dict) and daemon.get("running") is True),
            "managed daemon must report ready",
        )

    def env(self, *, isolated: bool, drop: tuple[str, ...] = ()) -> dict[str, str]:
        env = dict(os.environ)
        env["NPM_CONFIG_CACHE"] = str(self.npm_cache)
        if isolated:
            env["MOBE_HOME"] = str(self.isolated_home)
            env["HARNESS_STATE_DIR"] = str(self.isolated_state)
            env["MOBE_OWNER"] = "e2e"
            env["MOBE_USER_ID"] = "ou_" + "e2e0" * 8
            env["MOBE_NETWORK_ISOLATED"] = "1"
            env["MOBE_SERVICE_AUTOINSTALL"] = "0"
            env["MOBE_DAEMON_AUTOSTART"] = "0"
            for name in (
                "HARNESS_CONFIG",
                "MOBE_NODE_ID",
                "MOBE_AGENT_SESSION",
                "MOBE_MANAGED_WORKER",
                "MOBE_WORKER_ACTOR",
                "MOBE_WORKER_SESSION_REF",
                "MOBE_WORKER_SESSION_REF_FILE",
            ):
                env.pop(name, None)
        for name in drop:
            env.pop(name, None)
        return env

    def invoke(
        self,
        *args: str,
        isolated: bool,
        exits: tuple[int, ...] = (0,),
        drop: tuple[str, ...] = (),
    ) -> Json:
        completed = self.invoke_text(*args, isolated=isolated, exits=exits, drop=drop)

        try:
            value = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ContractFailure(
                f"mobe {' '.join(args)} did not emit exactly one JSON value: "
                f"{completed.stdout.strip()!r}"
            ) from error
        require(isinstance(value, dict), "top-level JSON value must be an object")
        return value

    def invoke_text(
        self,
        *args: str,
        isolated: bool,
        exits: tuple[int, ...] = (0,),
        drop: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        try:
            completed = subprocess.run(
                [self.executable, *args],
                env=self.env(isolated=isolated, drop=drop),
                text=True,
                capture_output=True,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise ContractFailure(f"mobe executable not found: {self.executable}") from error
        except subprocess.TimeoutExpired as error:
            raise ContractFailure(f"command timed out: mobe {' '.join(args)}") from error

        self.last_returncode = completed.returncode
        if completed.returncode not in exits:
            raise ContractFailure(
                f"mobe {' '.join(args)} exited {completed.returncode}; "
                f"stderr={completed.stderr.strip()!r} stdout={completed.stdout.strip()!r}"
            )
        return completed


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractFailure(message)


def require_keys(value: Json, *keys: str) -> None:
    missing = [key for key in keys if key not in value]
    require(not missing, f"missing keys: {', '.join(missing)}")


def build_checks(runner: Runner, include_live: bool) -> list[Check]:
    checks: list[Check] = []

    def help_contract() -> None:
        value = runner.invoke("help", "--json", isolated=True)
        require(value.get("ok") is True, "help.ok must be true")
        usage = value.get("usage")
        require(isinstance(usage, str), "help.usage must be a string")
        for command in ("version", "doctor", "log", "message"):
            require(f"mobe {command}" in usage, f"help must advertise mobe {command}")
        require("mobe ps" not in usage, "help must not advertise the retired mobe ps (R7)")
        if runner.doctor_schema == "sealed":
            for command in ("mobe service", "mobe agent cell"):
                require(command in usage, f"sealed help must advertise {command}")

    checks.append(("help JSON and command inventory", help_contract))

    checks.append(("scoped idempotent logout", lambda: logout_contract(runner, require)))

    def reasoning_effort_contract() -> None:
        help_result = runner.invoke_text("agent", "start", "--help", isolated=True)
        require("--effort" in help_result.stdout, "agent start must advertise --effort")
        for harness, effort in (("codex", "bogus"), ("claude", "ultra"), ("pi", "high")):
            result = runner.invoke(
                "agent", "start", harness, "--name", "effort-contract",
                "--effort", effort, "--headless", "--json", isolated=True,
                exits=(1,),
            )
            require(result.get("ok") is False, "invalid effort must fail")
            require(
                result.get("code") == "INVALID_ARGUMENT",
                "invalid effort must fail before daemon access",
            )

    checks.append(("official reasoning effort validation", reasoning_effort_contract))

    def service_command_contract() -> None:
        if runner.doctor_schema != "sealed":
            return

        # R7 retired the top-level `ps` CLI command.  `daemon status` carries
        # the daemon block it used to expose; the equivalence can no longer be
        # checked against a second CLI spelling, so assert the invariant here.
        daemon = runner.invoke("daemon", "status", "--json", isolated=True)
        require(daemon.get("ok") is True, "daemon status.ok must be true")
        daemon_block = daemon.get("daemon")
        require(
            isinstance(daemon_block, dict)
            and isinstance(daemon_block.get("running"), bool),
            "daemon status must carry daemon.running as a boolean",
        )
        for restore_field in ("restoring", "restorePending"):
            if restore_field in daemon:
                require(
                    isinstance(daemon[restore_field], bool),
                    f"daemon status {restore_field} must be boolean",
                )

        retired_ps = runner.invoke("ps", "--json", isolated=True, exits=(2,))
        require(
            retired_ps.get("ok") is False and "daemon" not in retired_ps,
            "retired mobe ps must emit only a CLI error",
        )

        listing = runner.invoke(
            "org", "service", "list", "--json", isolated=True, exits=(1,)
        )
        require(listing.get("ok") is False, "offline service list must fail")
        require(
            listing.get("code") == "DAEMON_UNAVAILABLE",
            "offline service list must use DAEMON_UNAVAILABLE",
        )

        connecting = runner.invoke(
            "org", "service", "connect", "api", "--json", isolated=True, exits=(1,)
        )
        require(connecting.get("ok") is False, "offline service connect must fail")
        require(
            connecting.get("code") == "DAEMON_UNAVAILABLE",
            "offline service connect must use DAEMON_UNAVAILABLE",
        )

        daemon_help = runner.invoke_text("daemon", isolated=True, exits=(2,))
        require("service" in daemon_help.stdout + daemon_help.stderr, "daemon service missing")
        daemon_service_help = runner.invoke_text(
            "daemon", "service", isolated=True, exits=(2,)
        )
        for command in ("install", "uninstall", "status"):
            require(
                command in daemon_service_help.stdout + daemon_service_help.stderr,
                f"daemon service help must show {command}",
            )

        help_result = runner.invoke_text("org", "service", isolated=True, exits=(2,))
        help_text = help_result.stdout + help_result.stderr
        for command in ("connect", "disconnect", "guide", "list"):
            require(command in help_text, f"service help must show {command}")
        require(
            "installed" not in help_text and "mode" not in help_text,
            "bare org service must be help, not the retired daemon-status payload",
        )

        for old, new in (
            ("service", "org service"), ("fs", "org fs"),
        ):
            for suffix in ((), ("--json",)):
                retired = runner.invoke_text(old, *suffix, isolated=True, exits=(2,))
                tail = " --json" if suffix else ""
                require(retired.stdout == "", "moved paths must not fabricate a result")
                require(
                    retired.stderr == f"moved: mobe {old}{tail}  →  mobe {new}{tail}\n",
                    "moved paths must emit exactly one migration line",
                )

    checks.append(("service group and daemon-status command move", service_command_contract))

    def version_contract() -> None:
        value = runner.invoke("version", "--json", isolated=True)
        require_keys(
            value,
            "ok",
            "packageVersion",
            "localVersion",
            "registry",
        )
        require(value["ok"] is True, "version.ok must be true")
        require(isinstance(value["packageVersion"], str), "packageVersion must be a string")
        require(isinstance(value["localVersion"], str), "localVersion must be a string")
        require(re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", value["localVersion"]) is not None,
                "localVersion must look like a semantic version")
        require(isinstance(value["registry"], str), "registry must be a string")
        # Frozen TS reference binaries predate this reporting extension. Accept
        # its total absence, but never a partial or malformed current schema.
        update_keys = (
            "persistentUpdateSource",
            "installOrigin",
            "installKind",
            "track",
        )
        if any(key in value for key in update_keys):
            require_keys(value, *update_keys)
            require(
                value["persistentUpdateSource"] == value["registry"],
                "persistentUpdateSource must match the compatibility registry field",
            )
            require(
                value["installOrigin"] is None
                or isinstance(value["installOrigin"], str),
                "installOrigin must be a string or null",
            )
            require(
                value["installKind"]
                in {"script", "developer-index", "developer-vcs", "developer-local"},
                "installKind must be script or a developer install kind",
            )
            require(
                value["track"] in {None, "stable", "nightly", "internal"},
                "track must be a release track or null",
            )
            require(
                "dependencyLock" not in value,
                "dependencyLock was removed with the git upgrade path",
            )

    checks.append(("version JSON schema", version_contract))

    def isolated_daemon_status_contract() -> None:
        value = runner.invoke("daemon", "status", "--json", isolated=True)
        require(value == {"ok": True, "daemon": {"running": False}},
                "isolated daemon status must report a stopped daemon without creating state")

    checks.append(("isolated daemon status is side-effect free", isolated_daemon_status_contract))

    def uninitialized_home_contract() -> None:
        missing = runner.isolated_home.parent / "never-initialized-home"
        env = runner.env(isolated=True)
        env["MOBE_HOME"] = str(missing)
        completed = subprocess.run(
            [runner.executable, "daemon", "status", "--json"],
            env=env, text=True, capture_output=True,
            timeout=runner.timeout, check=False,
        )
        require(completed.returncode == 1, "uninitialized-home daemon status must exit 1")
        value = json.loads(completed.stdout)
        require(value.get("ok") is False, "uninitialized-home daemon status must fail")
        require(value.get("code") == "MOBE_HOME_NOT_INITIALIZED",
                "uninitialized-home daemon status must use MOBE_HOME_NOT_INITIALIZED")
        # Fact-reporting contract: name the path and its source, no remedies.
        require(str(missing) in str(value.get("error")),
                "uninitialized-home error must name the configured path")
        require("MOBE_HOME environment variable" in str(value.get("error")),
                "uninitialized-home error must name the MOBE_HOME source")
        require("mobe init" not in str(value.get("error")),
                "uninitialized-home error must not prescribe remedies")
        require(not missing.exists(),
                "a failing command must never create the home")

    checks.append(("uninitialized home fails loud with path and source",
                   uninitialized_home_contract))

    def upgrade_contract() -> None:
        # The upgrade status surface is py-only: the sealed TS reference and
        # the resolver-test CLI stubs do not advertise it, so gate the whole
        # check on the implementation's own help inventory.  The py build
        # advertises it (pinned by tests/shell/cli/installation/test_cli_autoupdate.py),
        # which keeps this check strict where the command exists without
        # demanding it elsewhere.
        usage = runner.invoke("help", "--json", isolated=True)
        if "mobe daemon" not in usage.get("usage", ""):
            return
        value = runner.invoke("daemon", "upgrade", "status", "--json", isolated=True)
        require(value.get("ok") is True, "daemon upgrade status.ok must be true")
        require(isinstance(value.get("platform"), str), "daemon upgrade status.platform must be a string")
        require(isinstance(value.get("installed"), bool), "daemon upgrade status.installed must be boolean")
        require(isinstance(value.get("loaded"), bool), "daemon upgrade status.loaded must be boolean")
        require(
            isinstance(value.get("autoUpgradeEnabled"), bool),
            "daemon upgrade status.autoUpgradeEnabled must be boolean (on by default "
            "for script installs, always off for developer installs)",
        )
        kind = value.get("installKind")
        require(kind in {"script", "developer-index", "developer-vcs", "developer-local"},
                "upgrade status must identify the installation")
        for key in ("currentVersion", "availableVersion"):
            require(key in value and (value[key] is None or isinstance(value[key], str)),
                    f"upgrade status.{key} must be present and either a string or null")
        require("pendingRestart" in value and "pendingRestartState" in value,
                "upgrade status must report pending restart and its state")
        required = value["pendingRestartState"] in {"waiting", "unverified"}
        require(value.get("restartRequired") is required and "restartHint" in value
                and value["restartHint"] == ("mobe daemon restart" if required else None),
                "upgrade status must distinguish installed wheels from a completed restart")
        if kind == "script":
            require(value.get("track") in {"stable", "nightly", "internal"},
                    "a script install must report its track")
        else:
            require("track" in value and value["track"] is None and value["availableVersion"] is None
                    and value["autoUpgradeEnabled"] is False,
                    "developer installs must report no track, no offered version and a disabled timer")
        schedule = value.get("schedule")
        require(
            isinstance(schedule, list) and len(schedule) == 2,
            "daemon upgrade status.schedule must hold the two daily runs",
        )
        for point in schedule:
            require(
                isinstance(point, dict)
                and isinstance(point.get("hour"), int)
                and isinstance(point.get("minute"), int),
                "each schedule point must be {hour, minute} integers",
            )
        require("lastRun" in value and value["lastRun"] is None,
                "daemon upgrade status.lastRun must be null before the first run")
        last_run_file = runner.isolated_state / "autoupdate-last.json"
        require(not last_run_file.exists(), "upgrade status must be side-effect free")
        interrupted = {
            "ok": False,
            "code": "UPGRADE_INTERRUPTED",
            "at": "2026-08-07T03:17:00Z",
            "error": "upgrade ended before reporting a result",
        }
        last_run_file.write_text(json.dumps(interrupted), encoding="utf-8")
        try:
            value = runner.invoke("daemon", "upgrade", "status", "--json", isolated=True)
            require(value.get("lastRun") == interrupted,
                    "daemon upgrade status must preserve an interrupted result when offline")
        finally:
            last_run_file.unlink(missing_ok=True)

    checks.append(("isolated upgrade status schema (py)", upgrade_contract))

    def log_contract() -> None:
        logs = runner.isolated_state / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        entries = [
            {
                "ts": "2026-08-07T00:00:00.000Z",
                "level": "info",
                "component": "contract",
                "name": "contract-daemon",
                "event": "send.received",
                "correlationId": "contract-message",
                "conversationId": "contract-conversation",
            },
            {
                "ts": "2026-08-07T00:00:01.000Z",
                "level": "info",
                "component": "contract",
                "name": "contract-daemon",
                "event": "delivery.accepted",
                "correlationId": "other-message",
            },
        ]
        payload = "\n".join(json.dumps(entry, separators=(",", ":")) for entry in entries)
        (logs / "contract.jsonl").write_text(payload + "\n{malformed\n", encoding="utf-8")
        value = runner.invoke(
            "log", "--correlation-id", "contract-message", "--json", isolated=True
        )
        require(value.get("ok") is True, "log.ok must be true")
        require(value.get("skippedLines") == 1, "log must count malformed JSONL lines")
        require(isinstance(value.get("entries"), list) and len(value["entries"]) == 1,
                "log must filter by exact correlation ID")
        require(value["entries"][0].get("event") == "send.received", "log returned the wrong entry")

        workers = logs / "workers"
        workers.mkdir()
        (workers / "pi-contract-worker.jsonl").write_text(
            json.dumps(
                {
                    "ts": "2026-08-07T00:00:02.000Z",
                    "level": "error",
                    "component": "pi-worker",
                    "name": "contract-worker",
                    "event": "worker.exited",
                    "runtime": "pi",
                    "returnCode": 23,
                },
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        scoped = runner.invoke(
            "log",
            "--component", "pi-worker",
            "--name", "contract-worker",
            "--level", "error",
            "--json",
            isolated=True,
        )
        require(
            isinstance(scoped.get("entries"), list)
            and len(scoped["entries"]) == 1
            and scoped["entries"][0].get("event") == "worker.exited",
            "log must recurse into worker routes and apply scope filters",
        )

    checks.append(("isolated log filtering and damage accounting", log_contract))

    def reversed_log_window() -> None:
        value = runner.invoke(
            "log",
            "--since", "2026-08-07T02:00:00Z",
            "--until", "2026-08-07T01:00:00Z",
            "--json",
            isolated=True,
            exits=(1,),
        )
        require(value.get("ok") is False, "invalid log window must fail")
        require("--since must not be later than --until" in str(value.get("error")),
                "invalid log window must explain the ordering error")

    checks.append(("isolated log invalid-window error", reversed_log_window))

    def unavailable_command(name: str, args: tuple[str, ...]) -> Callable[[], None]:
        def check() -> None:
            value = runner.invoke(*args, isolated=True, exits=(1,))
            require(value.get("ok") is False, f"isolated {name} must fail")
            require(value.get("code") == "DAEMON_UNAVAILABLE", f"isolated {name} must use DAEMON_UNAVAILABLE")
            # Fact-reporting contract: the error must name the socket it
            # tried and the OS-level cause, and must not embed remedies
            # (guidance lives in skills/docs, not in string constants).
            require("daemon.sock" in str(value.get("error")),
                    f"isolated {name} must name the socket path")
            require("mobe init" not in str(value.get("error")),
                    f"isolated {name} must not prescribe remedies")
        return check

    checks.append((
        "isolated message send fails before delivery",
        unavailable_command("message send", (
            "message", "send", "--from", "@contract-source", "--to", "@contract-unreachable",
            "--summary", "probe", "probe", "--json"
        )),
    ))

    def local_summary_guard() -> None:
        value = runner.invoke(
            "message", "send",
            "--from", "@contract-source",
            "--to", "@contract-unreachable",
            "probe",
            "--json",
            isolated=True,
            exits=(1,),
        )
        require(value.get("ok") is False, "send without a summary must fail")
        # The guard fires locally, before the daemon is ever contacted.
        require(
            value.get("code") == "SUMMARY_REQUIRED",
            "send without a summary must fail locally with SUMMARY_REQUIRED",
        )

    checks.append((
        "isolated message send without summary fails locally",
        local_summary_guard,
    ))
    checks.append((
        "isolated message ack fails before acknowledgement",
        unavailable_command("message ack", (
            "message", "ack", "--from", "@contract-source", "00000000-0000-4000-8000-000000000000", "--json"
        )),
    ))
    checks.append((
        "isolated targets fails before discovery",
        unavailable_command("message targets", ("message", "targets", "--json")),
    ))

    def implicit_start_without_node_id() -> None:
        node_id = runner.isolated_home / "node-id"
        socket = runner.isolated_state / "daemon.sock"
        require(not node_id.exists(), "the isolated home must have no node-id before this check")
        require(not socket.exists(), "no isolated daemon may be running before this check")
        value = runner.invoke(
            "message", "targets", "--json",
            isolated=True,
            exits=(1,),
            drop=("MOBE_DAEMON_AUTOSTART",),
        )
        require(value.get("ok") is False, "implicit start without a node id must fail")
        require(
            value.get("code") == "NODE_ID_NOT_CONFIGURED",
            "implicit start without a node id must use NODE_ID_NOT_CONFIGURED",
        )
        data = value.get("data")
        require(
            isinstance(data, dict)
            and isinstance(data.get("path"), str)
            and Path(data["path"]).resolve() == node_id.resolve(),
            "implicit start without a node id must name the node-id path in data.path",
        )
        require(not node_id.exists(), "a failed implicit start must not mint a node id")
        require(not socket.exists(), "a failed implicit start must leave no daemon socket")

    checks.append((
        "implicit daemon start without a node id fails before spawning",
        implicit_start_without_node_id,
    ))

    if include_live:
        def live_daemon_status_contract() -> None:
            runner.ensure_daemon()
            value = runner.invoke("daemon", "status", "--json", isolated=True)
            require(value.get("ok") is True, "daemon status.ok must be true")
            daemon = value.get("daemon")
            require(isinstance(daemon, dict) and isinstance(daemon.get("running"), bool),
                    "daemon status.daemon.running must be boolean")
            ipc_stats = daemon.get("ipcStats") if isinstance(daemon, dict) else None
            require(isinstance(ipc_stats, dict), "daemon status.daemon.ipcStats must be an object")
            require(
                isinstance(ipc_stats.get("runtime"), dict),
                "daemon status.daemon.ipcStats.runtime must be an object",
            )
            require(
                isinstance(ipc_stats.get("runtimeOverflowFolds"), int),
                "daemon status.daemon.ipcStats.runtimeOverflowFolds must be an integer",
            )
            require(
                isinstance(ipc_stats.get("coverageCpuMs"), (int, float)),
                "daemon status.daemon.ipcStats.coverageCpuMs must be numeric",
            )
            ipc_clients = daemon.get("ipcClients")
            require(
                isinstance(ipc_clients, dict),
                "daemon status.daemon.ipcClients must be an object",
            )
            require(
                isinstance(ipc_clients.get("active"), int)
                and isinstance(ipc_clients.get("highWater"), int)
                and isinstance(ipc_clients.get("limit"), int)
                and isinstance(ipc_clients.get("saturated"), bool),
                "daemon status.daemon.ipcClients must expose active, highWater, limit, and saturated",
            )
            require(
                ipc_clients["highWater"] >= ipc_clients["active"],
                "daemon status.daemon.ipcClients.highWater must cover active clients",
            )
            require(
                ipc_clients["saturated"]
                == (ipc_clients["active"] >= ipc_clients["limit"]),
                "daemon status.daemon.ipcClients.saturated must match active versus limit",
            )
            ipc_requests = daemon.get("ipcRequests")
            require(
                isinstance(ipc_requests, dict)
                and isinstance(ipc_requests.get("active"), int)
                and isinstance(ipc_requests.get("highWater"), int),
                "daemon status.daemon.ipcRequests must expose active and highWater",
            )
            require(
                ipc_requests["highWater"] >= ipc_requests["active"],
                "daemon status.daemon.ipcRequests.highWater must cover active requests",
            )

        checks.append(("live read-only daemon status schema", live_daemon_status_contract))

        def live_doctor_contract() -> None:
            value = runner.invoke("doctor", "--json", isolated=True, exits=(0, 1, 10))
            require(isinstance(value.get("ok"), bool), "doctor.ok must be boolean")
            require(
                value["ok"] is (runner.last_returncode == 0),
                "doctor.ok must be true exactly when doctor exits 0",
            )
            checks_value = value.get("checks")
            require(isinstance(checks_value, list) and checks_value, "doctor.checks must be a non-empty array")
            schema_version = value.get("schemaVersion")
            if schema_version == 1:
                require(runner.doctor_schema != "legacy", "legacy doctor mode received sealed schema v1")
                summary = value.get("summary")
                require(isinstance(summary, dict), "sealed doctor.summary must be an object")
                for status in ("ok", "warn", "fail", "unknown"):
                    require(isinstance(summary.get(status), int) and summary[status] >= 0,
                            f"sealed doctor.summary.{status} must be a non-negative integer")
                counts = {status: 0 for status in ("ok", "warn", "fail", "unknown")}
                for item in checks_value:
                    require(isinstance(item, dict), "each doctor check must be an object")
                    require(isinstance(item.get("name"), str), "doctor check name must be a string")
                    require(item.get("status") in counts,
                            "sealed doctor status must be ok, warn, fail, or unknown")
                    require(isinstance(item.get("detail"), str), "doctor check detail must be a string")
                    counts[item["status"]] += 1
                    if item["status"] != "ok":
                        action = item.get("action")
                        require(isinstance(action, dict), "non-ok sealed doctor check must have an action")
                        require(isinstance(action.get("command"), str) and action["command"],
                                "doctor action.command must be a non-empty string")
                        require(isinstance(action.get("description"), str) and action["description"],
                                "doctor action.description must be a non-empty string")
                require(summary == counts, "sealed doctor summary must count check statuses exactly")
                expected_exit = 1 if counts["fail"] else 10 if counts["unknown"] else 0
                require(runner.last_returncode == expected_exit,
                        "sealed doctor must exit 1 on any fail, else 10 on any unknown, else 0")
                require(value.get("exitCode") == expected_exit,
                        "sealed doctor.exitCode must equal its exit status")
            else:
                require(runner.doctor_schema != "sealed", "sealed doctor mode requires schemaVersion 1")
                require(runner.last_returncode in (0, 1), "legacy doctor must exit 0 or 1")
                for item in checks_value:
                    require(isinstance(item, dict), "each doctor check must be an object")
                    require(isinstance(item.get("name"), str), "doctor check name must be a string")
                    require(isinstance(item.get("ok"), bool), "legacy doctor check ok must be boolean")
                    require(isinstance(item.get("detail"), str), "doctor check detail must be a string")
                require(value["ok"] is all(item["ok"] for item in checks_value),
                        "legacy doctor.ok must equal the conjunction of check results")

        checks.append(("live read-only doctor schema", live_doctor_contract))

        def live_targets_contract() -> None:
            value = runner.invoke("message", "targets", "--json", isolated=True)
            targets = value.get("targets")
            require(isinstance(targets, list), "targets.targets must be an array")
            for target in targets:
                require(isinstance(target, dict), "each target must be an object")
                kind = target.get("targetKind")
                require(kind in {"agent", "user"},
                        "targets lists delivery promises only: agent or user "
                        "(nodes live in `mobe host list`, never here)")
                require(isinstance(target.get("targetUri"), str), "targetUri must be a string")
                if kind == "agent":
                    require(target["targetUri"].startswith("agent:"),
                            "agent targetUri must be canonical")
                    require(len(target["targetUri"].split(":")) == 4,
                            "agent targetUri must be the four-segment owner:machine:actor form")
                if kind == "user":
                    require(target["targetUri"].startswith("user:")
                            and len(target["targetUri"].split(":")) == 2,
                            "user targetUri must be user:<owner>")
                require(target.get("deliverable") is True,
                        "every listed target is deliverable by definition")
                require(isinstance(target.get("status"), str), "target status must be a string")

        checks.append(("live read-only target registry schema", live_targets_contract))

        def live_hosts_contract() -> None:
            value = runner.invoke("host", "list", "--json", isolated=True)
            hosts = value.get("hosts")
            require(isinstance(hosts, list), "hosts.hosts must be an array")
            require(len(hosts) >= 1, "a running daemon announces its own node")
            for host in hosts:
                require(isinstance(host, dict), "each host must be an object")
                require(isinstance(host.get("nodeId"), str) and host["nodeId"],
                        "host nodeId must be a non-empty string")
                require(":" not in host["nodeId"],
                        "host nodeId is a bare node id, never a URI")
                require(host.get("status") in {"online", "unknown"},
                        "host status must be online or unknown")
                observed_at = host.get("observedAtMs")
                age_ms = host.get("ageMs")
                require(observed_at is None or isinstance(observed_at, int),
                        "host observedAtMs must be an integer or null")
                require(age_ms is None or isinstance(age_ms, int) and age_ms >= 0,
                        "host ageMs must be a non-negative integer or null")
                require(isinstance(host.get("stale"), bool),
                        "host stale must be a boolean")
                if observed_at is None:
                    require(age_ms is None and host["stale"] is True
                            and host["status"] == "unknown",
                            "missing host evidence must be stale and unknown")
                if isinstance(age_ms, int) and age_ms > 60_000:
                    require(host["status"] == "unknown",
                            "expired host evidence must be unknown")
                require(host.get("lastError") is None
                        or isinstance(host.get("lastError"), str),
                        "host lastError must be null or a string")

        checks.append(("live read-only host list schema", live_hosts_contract))

    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mobe", default=None, help="mobe executable to test")
    parser.add_argument("--timeout", type=float, default=45.0, help="per-command timeout in seconds")
    parser.add_argument(
        "--isolated-only",
        action="store_true",
        help="skip managed isolated daemon checks (daemon status, doctor, targets)",
    )
    parser.add_argument(
        "--doctor-schema",
        choices=("auto", "sealed", "legacy"),
        default="auto",
        help="require the sealed 71ea88c or legacy doctor JSON shape (default: accept and validate either)",
    )
    args = parser.parse_args()

    if args.mobe is not None:
        executable_source = "--mobe"
        executable_value = args.mobe
    elif "MOBE_BIN" in os.environ:
        executable_source = "MOBE_BIN"
        executable_value = os.environ["MOBE_BIN"]
    else:
        executable_source = "mobe on PATH"
        executable_value = "mobe"

    try:
        executable = resolve_mobe_executable(executable_value, executable_source)
    except ContractFailure as error:
        print(f"RESULT FAIL 0/0: {error}")
        return 1

    runner = Runner(executable, args.timeout, args.doctor_schema)
    failures: list[tuple[str, str]] = []
    checks = build_checks(runner, include_live=not args.isolated_only)
    try:
        for name, check in checks:
            try:
                check()
            except Exception as error:  # report every independent contract
                failures.append((name, str(error)))
                print(f"FAIL {name}: {error}")
            else:
                print(f"PASS {name}")
    finally:
        runner.close()

    passed = len(checks) - len(failures)
    if failures:
        print(f"RESULT FAIL {passed}/{len(checks)}")
        return 1
    print(f"RESULT PASS {passed}/{len(checks)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
