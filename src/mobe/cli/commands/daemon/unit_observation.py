"""Observation helpers for ``daemon service`` and ``daemon stop``.

Z-8 N2 (2026-11-17): the wait after a service install is the one ``daemon
start`` wait (``_wait_for_daemon``); this module only adapts the manager's
"is the unit's job running" observation to it. KP-092 option B (owner,
2026-11-17): the additive ``daemon stop`` fields for a loaded unit this
installation cannot attribute.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
import plistlib
from subprocess import TimeoutExpired
from typing import Any, NoReturn
from xml.parsers.expat import ExpatError

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import JsonObject, is_start_verdict
from mobe.cli.output import render_generic


JOB_EXIT_GRACE_SECONDS = 2.0
JOB_POLL_SECONDS = 0.25
_BACKGROUND_PRIORITY_DETAIL = (
    "the launchd service file declares Background priority; launchd may throttle "
    "disk I/O and delay worker startup"
)
_BACKGROUND_PRIORITY_RECOVERY = (
    "Run `mobe daemon service install --yes` to rewrite the service. The daemon "
    "will restart briefly."
)


def _background_priority_file(path: object) -> bool:
    if not isinstance(path, (str, Path)):
        return False
    try:
        plist = plistlib.loads(Path(path).read_bytes())
    except (OSError, plistlib.InvalidFileException, ExpatError, TypeError, ValueError):
        return False
    return isinstance(plist, dict) and plist.get("ProcessType") == "Background"


def background_priority_drift(manager: Any, status: Any) -> bool:
    return (
        getattr(status, "platform", None) == "launchd"
        and getattr(status, "installed", False) is True
        and getattr(status, "attributed", None) is True
        and _background_priority_file(getattr(status, "unit_path", None))
    )


def background_priority_action(
    manager: Any, status: Any
) -> tuple[str, str, str] | None:
    if not background_priority_drift(manager, status):
        return None
    return (
        _BACKGROUND_PRIORITY_DETAIL,
        "mobe daemon service install --yes",
        _BACKGROUND_PRIORITY_RECOVERY,
    )


def reregister_steps(platform: str, unit_path: object) -> str:
    path = Path(unit_path)
    unload = (
        f"launchctl bootout gui/$(id -u)/{path.stem}"
        if platform == "launchd"
        else f"systemctl --user disable --now {path.name}"
    )
    return (
        f"If {path} was written by an older mobe, re-register the service: "
        f"`{unload}`, move the file out of {path.parent}, then run "
        "`mobe daemon service install --yes`."
    )


def doctor_failure_action(
    failures: list[str],
    metrics: JsonObject,
    priority_action: tuple[str, str, str] | None,
    missing_loaded_file: bool,
    supervision_lost: bool,
) -> JsonObject:
    if missing_loaded_file:
        description, command, recovery = (
            "Manually unload the stale supervisor label, then reinstall the service.",
            "mobe daemon service status --json",
            None,
        )
    elif supervision_lost:
        description, command, recovery = (
            "Repair supervisor custody and any template drift.",
            "mobe doctor --fix",
            None,
        )
    elif priority_action:
        description, command, recovery = priority_action
    else:
        description, command, recovery = (
            "Reconcile the owned service and verify serving process custody.",
            "mobe doctor --fix",
            None,
        )
    return {
        "name": "daemon-service",
        "status": "fail",
        "detail": "; ".join(failures),
        "action": {
            "command": command,
            "description": recovery or description,
        },
        "metrics": metrics,
    }


def service_status_render(data: Mapping[str, object]) -> str:
    rendered = render_generic(data)
    priority_drift = (
        data.get("platform") == "launchd"
        and data.get("attributed") is True
        and _background_priority_file(data.get("unitPath"))
    )
    if not priority_drift:
        return rendered
    step = (
        "Run `mobe doctor` for the next step."
        if data.get("supervision") == "lost"
        else _BACKGROUND_PRIORITY_RECOVERY
    )
    return f"{rendered}\n\npriority: {_BACKGROUND_PRIORITY_DETAIL}\nnext: {step}"


def install_failure(
    manager: Any,
    error: BaseException,
    reason_for: Callable[[BaseException], str],
    serving_pid: Callable[[], int | None],
) -> NoReturn:
    """Report only what was observed: a probe without an answer proves nothing."""

    services = get_services()
    running = False
    try:
        running = manager.status().running is True
    except (RuntimeError, OSError, TimeoutExpired):
        pass
    running = running or serving_pid() is not None
    state = (
        "the daemon is still running"
        if running
        else "mobe could not confirm that the daemon is running"
    )
    raise services.CliError(
        "SERVICE_MANAGER_FAILED",
        f"service installation failed: {error}; {state}. "
        "Fix the reported supervisor or file problem, then run "
        "`mobe daemon service install --yes` to recover.",
        {"reason": reason_for(error)},
    ) from error


def _startup_waiter(state_dir: Path) -> Callable[[Callable[[], bool]], bool]:
    """Run the one ``daemon start`` wait for a unit's daemon; the manager only
    observes whether the unit's job is running (N2, 2026-11-17).

    A job that ran and then stayed down for the exit grace is a crash; a job
    never observed running is just slow to spawn and falls under the wait's
    own no-progress budget. Returns False when the wait gives up.
    """

    from datetime import UTC, datetime

    from mobe.cli.commands.common.daemon_start import (
        _daemon_startup_phase_summary,
    )
    from mobe.cli.commands.common.support import (
        DAEMON_START_IDLE_BUDGET_SECONDS,
    )

    spawned_at = datetime.now(UTC)

    def wait(job_running: Callable[[], bool]) -> bool:
        services = get_services()
        seen_running = False
        down_since: float | None = None
        checked_at: float | None = None
        exited = False

        def job_exited() -> bool:
            nonlocal seen_running, down_since, checked_at, exited
            now = services.time.monotonic()
            if exited or (
                checked_at is not None and now - checked_at < JOB_POLL_SECONDS
            ):
                return exited
            checked_at = now
            if job_running():
                seen_running, down_since = True, None
            elif seen_running:
                down_since = now if down_since is None else down_since
                exited = now - down_since >= JOB_EXIT_GRACE_SECONDS
            return exited

        try:
            services._wait_for_daemon(
                timeout=DAEMON_START_IDLE_BUDGET_SECONDS,
                startup_progress=lambda: _daemon_startup_phase_summary(
                    state_dir, spawned_at=spawned_at
                ),
                job_exited=job_exited,
            )
        except services.CliError as error:
            if is_start_verdict(error):
                return False
            raise
        return True

    return wait


def unattributed_unit_fields(status: Any | None) -> JsonObject:
    """Additive ``daemon stop`` fields for a LOADED, unattributable unit.

    Empty (the keys are absent, like ``survivingPid``) when there is no such
    unit or it is not loaded, so nothing else about the answer changes. Names
    and values are those of ``daemon service status --json``; the unit path is
    deliberately left out.
    """

    if status is None or status.loaded is not True:
        return {}
    return {
        "supervisorMayRestart": True,
        "unattributedSupervisor": {
            "platform": status.platform,
            "unit": status.unit,
            "attributed": False,
            "ownershipReason": getattr(status, "ownership_reason", None),
        },
    }
