"""Say that a harness program is missing, before anything tries to run it.

One check, called by `agent.start` and `lifecycle.start` before they write, by every lifecycle ensure (which covers
resume and the dormant wake) and by the harness port's `start` (other cell members start there, not through
lifecycle). The install addresses live only in `mobe/error/install_pages.json`; the GUI build reads the same file.
The text never names a stored path: a stored command that is gone reads like a missing program, and it is never
replaced by another program here. Nothing retries after an install, so the next step says to start by hand.

A start a message asked for is refused by `agent.start` before anything is written, so nothing would show on the
Agent. `record_refused_start` writes a settled failed start, without running any step, for `startupFailure`; one is
kept while it is what the Agent shows. At daemon start, `restorable` does the same and marks that one row failed,
which a restart leaves for a person, and the other Agents are restored.

Only a new launch needs the program: programs update themselves, and the old path goes while the old process keeps
running. So a member that may be running is never refused (`running`), and the restore asks only when it would
relaunch, never when it takes a terminal over.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import replace
from importlib.resources import files
from uuid import uuid4

from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.kernel import DaemonRequestError, ipc_errors

INSTALL_PAGES: dict[str, str] = json.loads(files("mobe.error").joinpath("install_pages.json").read_text("utf-8"))


def missing_program(harness: str, command: object) -> str | None:
    if harness not in INSTALL_PAGES:
        return None
    named = command[0] if command else None
    if named is None and harness == "claude":
        named = os.environ.get("MOBE_CLAUDE_EXECUTABLE")
    if shutil.which(named or harness) is not None:
        return None
    return (
        f"{harness} was not found. Install it first: {INSTALL_PAGES[harness]} . Then start the Agent again yourself. "
        "If it is installed, make sure the daemon's PATH contains it and restart the daemon."
    )


def require_program(harness: str, command: object, running: Callable[[], bool] = lambda: False) -> None:
    text = missing_program(harness, command)
    if text is not None and not running():
        raise DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, text)


def record_refused_start(app, row, error: Exception) -> None:
    if getattr(error, "code", None) != ipc_errors.HARNESS_BINARY_MISSING:
        return
    manager, agent = app._lifecycle_manager, app.agents.get(row.name)
    if manager is None or agent is None:
        return
    target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
    operation = replace(LifecycleOperation.resume(f"start-refused:{uuid4().hex}", target),
                        observed_entity_token=agent.entity_token)
    manager.record_refusal(operation, f"{error.code}: {error}", error.code)
    if (directory := getattr(app, "_agent_directory", None)) is not None:
        directory.notice()


def restorable(app, row) -> bool:
    text = missing_program(row.harness, row.command)
    if text is None:
        return True
    app._log("warn", "daemon", "harness.restore.program_missing", actor=row.name, harness=row.harness)
    try:
        record_refused_start(app, row, DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, text))
        app.desired_state.mark_harness_failed(row.harness, row.name, row.member)
    except Exception as error:  # noqa: BLE001 - one row's bookkeeping must not stop the other restores
        app._log("warn", "daemon", "harness.restore.refusal_unrecorded", actor=row.name,
                 errorType=type(error).__name__)
    return False
