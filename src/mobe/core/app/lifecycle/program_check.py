"""Say that a harness program is missing, before anything tries to run it.

One check, called by `agent.start` and `lifecycle.start` before they write, by every lifecycle ensure (which covers
resume and the dormant wake) and by the harness port's `start` (other cell members start there, not through
lifecycle). The install addresses live only in `mobe/error/install_pages.json`; the GUI build reads the same file.
The text never names a stored path: a stored command that is gone reads like a missing program, and it is never
replaced by another program here. Nothing retries after an install, so the next step says to start by hand.

A start in a terminal is also refused when keys would have to be passed to it or when the program cannot use the
chosen model vendor. These refusals carry their own codes, and a message start and a restore record them like a
missing program. Rule and text come from `agent_start/preflight.py`, so a restore says what a start by hand says.

A start a message asked for is refused by `agent.start` before anything is written, so nothing would show on the
Agent. `record_refused_start` writes a settled failed start, without running any step, for `startupFailure`; one is
kept while it is what the Agent shows. A model vendor saved on the Agent only is written into that record, because a
failure whose choice differs from the saved one counts as outdated and is not shown. At daemon start, `restorable` does the same and marks that one row failed,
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

_RECORDED = (ipc_errors.HARNESS_BINARY_MISSING, ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
             ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED)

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
    if getattr(error, "code", None) not in _RECORDED:
        return
    manager, agent = app._lifecycle_manager, app.agents.get(row.name)
    if manager is None or agent is None:
        return
    if error.code == ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED and row.member in (None, row.name):
        row = replace(row, model=agent.model, model_provider=agent.provider)
    try:
        target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
        operation = replace(LifecycleOperation.resume(f"start-refused:{uuid4().hex}", target),
                            observed_entity_token=agent.entity_token)
        manager.record_refusal(operation, f"{error.code}: {error}", error.code)
    except Exception as failure:  # noqa: BLE001 - the refusal itself stands whether or not it can be kept
        app._log("warn", "daemon", "harness.start.refusal_unrecorded", actor=row.name,
                 errorType=type(failure).__name__)


def _settings_refusal(app, row) -> DaemonRequestError | None:
    """The refusal a start by hand would give this terminal row for its model choice or its keys, else None."""

    from mobe.core.app.application.actors.agent_start.preflight import check_model_choice, key_refusal
    from mobe.core.app.application.model_binding.admission import status
    from mobe.core.runtime.agent.interface import LogicalConfiguration

    agent = app.agents.get(row.name)
    if agent is None:
        return None
    try:
        check_model_choice(row, agent)
    except DaemonRequestError as refusal:
        return refusal
    try:
        member = row.member or row.name
        binding = status(app, agent, member if member != row.name else agent.uri).binding
        logical = binding is not None and isinstance(binding.configuration, LogicalConfiguration)
        return key_refusal(app, agent, row, logical=logical)
    except Exception as error:  # noqa: BLE001 - unreadable settings are left to the launcher
        app._log("warn", "daemon", "harness.restore.secrets_unread", actor=row.name,
                 errorType=type(error).__name__)
        return None


def restorable(app, row) -> bool:
    text = missing_program(row.harness, row.command)
    refusal = (DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, text) if text is not None
               else _settings_refusal(app, row))
    if refusal is None:
        return True
    app._log("warn", "daemon", "harness.restore.start_refused", actor=row.name, harness=row.harness,
             code=refusal.code)
    record_refused_start(app, row, refusal)
    try:
        app.desired_state.mark_harness_failed(row.harness, row.name, row.member)
    except Exception as error:  # noqa: BLE001 - one row's bookkeeping must not stop the other restores
        app._log("warn", "daemon", "harness.restore.mark_failed_failed", actor=row.name,
                 errorType=type(error).__name__)
    return False
