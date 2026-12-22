"""Safe launchd ProcessType migration for supervised upgrades.

The upgrade restart has a 120-second hard cap and launchd allows 120 seconds
for daemon exit. The existing supervisor stop contract adds 30 seconds beyond
that allowance. This module reserves that 30-second slack for recovery, so a
forward migration cannot consume the whole restart budget while the old job is
down. Once recovery starts, it gets its own 150-second deadline and may exceed
the outer 120-second restart cap to restore the old service.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from typing import Any

from mobe.kernel import (
    deliver_main_termination,
    supported_main_termination_signals,
)

from ..types import ServiceCommandError, ServiceStatus


_BACKGROUND_PROCESS_TYPE = "<key>ProcessType</key>\n  <string>Background</string>"
_INTERACTIVE_PROCESS_TYPE = "<key>ProcessType</key>\n  <string>Interactive</string>"
_RECOVERY_RESERVE_SECONDS = 30.0
_RECOVERY_DEADLINE_SECONDS = 150.0
_AGENT_ENV_MARKERS = frozenset(
    {
        "MOBE_AGENT_DIR",
        "MOBE_AGENT_SESSION",
        "MOBE_WORKER_ACTOR",
        "MOBE_WORKER_SESSION_REF",
        "MOBE_WORKER_SESSION_REF_FILE",
        "MOBE_MANAGED_WORKER",
    }
)
_FAILURES = (KeyboardInterrupt, OSError, ServiceCommandError, subprocess.TimeoutExpired)


def migrate(manager: Any, before: ServiceStatus, *, deadline: float | None) -> bool:
    existing = manager._existing_text()
    caller = _caller_location(manager, before)
    if (
        not before.loaded
        or before.attributed is not True
        or existing is None
        or manager._ownership_reason(existing, loaded=True) is not None
        or before.pid is None
        or caller is not False
        or existing.count(_BACKGROUND_PROCESS_TYPE) != 1
    ):
        return False
    forward_deadline = _forward_deadline(deadline)
    if deadline is not None and forward_deadline <= time.monotonic():
        return False
    migrated = existing.replace(_BACKGROUND_PROCESS_TYPE, _INTERACTIVE_PROCESS_TYPE, 1)
    signal_state: dict[str, int | None] = {"signum": None}
    try:
        previous_handlers = _install_signal_handlers(signal_state)
    except (OSError, ValueError):
        return False
    try:
        try:
            manager._unload(deadline=forward_deadline)
            manager._atomic_write(migrated)
            manager._load(deadline=forward_deadline)
        except _FAILURES as error:
            recovery_deadline = time.monotonic() + _RECOVERY_DEADLINE_SECONDS
            try:
                _restore_old_service(
                    manager, existing, before.pid, recovery_deadline
                )
            except _FAILURES as recovery_error:
                raise ServiceCommandError(
                    "launchd priority migration failed and the old service could not "
                    "be restored. Run `mobe daemon service install --yes` manually",
                    reason="service-recovery-failed",
                ) from recovery_error
            raise ServiceCommandError(
                f"launchd priority migration failed; the old service was restored "
                f"and is running: {error}",
                reason="service-priority-migration-failed",
            ) from error
    finally:
        _restore_signal_handlers(previous_handlers)
        signum = signal_state["signum"]
        if signum is not None:
            deliver_main_termination(signum)
    return True


def _forward_deadline(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    return deadline - _RECOVERY_RESERVE_SECONDS


def _restore_old_service(
    manager: Any,
    previous: str,
    previous_pid: int,
    deadline: float | None,
) -> None:
    _ensure_unloaded(manager, deadline)
    manager._atomic_write(previous)
    manager._load(deadline=deadline)
    _wait_for_new_running_pid(manager, previous_pid, deadline)


def _ensure_unloaded(manager: Any, deadline: float | None) -> None:
    try:
        manager._unload(deadline=deadline)
    except _FAILURES as error:
        try:
            loaded = manager.status(deadline=deadline).loaded
        except _FAILURES:
            raise error
        if not loaded:
            return
    while True:
        if not manager.status(deadline=deadline).loaded:
            return
        _sleep_with_deadline(manager, deadline, "waiting for launchd to unload")


def _wait_for_new_running_pid(
    manager: Any, previous_pid: int, deadline: float | None
) -> None:
    while True:
        status = manager.status(deadline=deadline)
        if (
            status.loaded
            and status.running
            and status.pid is not None
            and status.pid != previous_pid
        ):
            return
        _sleep_with_deadline(manager, deadline, "waiting for recovered launchd service")


def _sleep_with_deadline(manager: Any, deadline: float | None, operation: str) -> None:
    delay = 0.25
    if deadline is not None:
        delay = min(delay, max(0.0, deadline - time.monotonic()))
        if delay <= 0:
            raise ServiceCommandError(
                f"service recovery deadline expired while {operation}",
                reason="service-recovery-failed",
            )
    manager.sleep(delay)


def _caller_location(manager: Any, before: ServiceStatus) -> bool | None:
    if _service_environment_matches(manager, before):
        return True
    current = os.getpid()
    seen: set[int] = set()
    while current > 0:
        if current == before.pid:
            return True
        if current == 1:
            return False
        if current in seen:
            return None
        seen.add(current)
        parent = manager.parent_pid(current)
        if parent is None:
            return None
        current = parent
    return False


def _service_environment_matches(manager: Any, before: ServiceStatus) -> bool:
    environment = os.environ
    if any(name in environment for name in _AGENT_ENV_MARKERS):
        return True
    return (
        environment.get("MOBE_SERVICE_MANAGED") == "1"
        and environment.get("MOBE_SERVICE_MANAGER") == "launchd"
        and environment.get("MOBE_SERVICE_UNIT") == before.unit
        and environment.get("MOBE_HOME") == str(manager.config.mobe_home.resolve())
        and environment.get("HARNESS_STATE_DIR") == str(manager.config.state_dir.resolve())
    )


def _install_signal_handlers(state: dict[str, int | None]) -> dict[int, Any]:
    previous: dict[int, Any] = {}
    handler = _signal_handler(state)
    try:
        for signum in supported_main_termination_signals():
            previous[signum] = signal.signal(signum, handler)
    except (OSError, ValueError):
        _restore_signal_handlers(previous)
        raise
    return previous


def _restore_signal_handlers(previous: dict[int, Any]) -> None:
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def _signal_handler(state: dict[str, int | None]):
    def remember(signum: int, _frame: Any) -> None:
        if state["signum"] is None:
            state["signum"] = signum

    return remember


__all__ = ["migrate"]
