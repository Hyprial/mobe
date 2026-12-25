"""Say that a harness program is missing, before anything tries to run it.

One check, called by `agent.start` and `lifecycle.start` before they write, by every lifecycle ensure (which covers
resume and the dormant wake) and by the harness port's `start` (other cell members start there, not through
lifecycle). The install addresses live only in `mobe/error/install_pages.json`; the GUI build reads the same file.
The text never names a stored path. The check and the start share one rule, ``program_to_run``. A stored program that
is gone is replaced by the one on PATH only when it has the program's own name (an update moved it); a wrapper of the
user's is refused with its own text. ``MOBE_CLAUDE_EXECUTABLE`` is used only when ``claude`` is not on PATH. The
terminal gets the replaced path; a message start and a restore save nothing new, and a start by hand stores it, as
before. Nothing retries by itself after an install, so the next step says to start by hand; a later message is a new
request for a member that messages start, and none starts a row a restart marked failed.

A start in a terminal is also refused when keys would have to be passed to it or when the program cannot use the
chosen model vendor. These refusals carry their own codes, and a message start and a restore record them like a
missing program. Rule and text come from `agent_start/preflight.py`, so a restore says what a start by hand says.
Such a record is not added when the member has had an operation since ``start_mark``, so an older refusal never covers
a later start or stop.
A model choice saved on the Agent only is written into the record of a refused choice, because a failure whose choice
differs from the saved one counts as outdated and is not shown.

A start a message asked for is refused by `agent.start` before anything is written, so nothing would show on the
Agent. `record_refused_start` writes a settled failed start, without running any step, for `startupFailure`; one is
kept while it is what the Agent shows. A model vendor saved on the Agent only is written into that record, because a
failure whose choice differs from the saved one counts as outdated and is not shown. At daemon start, `restorable` does the same and marks that one row failed,
which a restart leaves for a person, and the other Agents are restored. It asks about the settings before the
program, in the order of a start by hand.

The stored row keeps the choice its member was started with, while the one saved on the Agent can change. So a restore
and the wake of a sleeping Agent (`wake_refused`) hold the Agent's own member against the Agent's choice first, as a
start by hand does; the row alone would let Claude run without a word on the Claude account this Agent was signed in
to. The row is not rewritten.
A wake writes its refusal under the id of that wake, so it is tried again only for a new message.

Only a new launch needs the program: programs update themselves, and the old path goes while the old process keeps
running. So a member that may be running is never refused (`running`), and the restore asks only when it would
relaunch, never when it takes a terminal over.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.runtime.ports.interface import with_saved_choice
from mobe.identity import desired_generation
from mobe.kernel import DaemonRequestError, ipc_errors

_RECORDED = (ipc_errors.HARNESS_BINARY_MISSING, ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
             ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED)

INSTALL_PAGES: dict[str, str] = json.loads(files("mobe.error").joinpath("install_pages.json").read_text("utf-8"))


EXPECTED_ROW: ContextVar[str | None] = ContextVar("mobe_expected_start_row", default=None)


def row_stands(app, generation: str) -> bool:
    """Whether a stored member with exactly these settings and status is still there."""

    return any(desired_generation(row) == generation for row in app.desired_state.load().harnesses)


def _file_name(stored: str) -> str:
    return re.split(r"[\\/]", stored)[-1]


def _own_name(harness: str, stored: str) -> bool:
    """Whether *stored* is the program under its own name, as an update leaves it, and not a wrapper of the user's."""

    return _file_name(stored).lower() in (harness, f"{harness}.exe", f"{harness}.cmd")


def program_to_run(harness: str, command: object) -> str | None:
    """The program a start runs, or None.

    The stored one while it is there. A stored program that is gone is replaced only when it has the program's own name;
    then, and without a stored command, the one on PATH is used, else Claude's variable.
    """

    stored = command[0] if command else None
    if stored:
        if Path(stored).exists() or (_file_name(stored) == stored and shutil.which(stored) is not None):
            return stored
        if not _own_name(harness, stored):
            return None
    found = shutil.which(harness)
    if found is None and harness == "claude":
        found = shutil.which(os.environ.get("MOBE_CLAUDE_EXECUTABLE") or harness)
    return None if found is None else os.path.abspath(found)


def with_program(spec):
    """*spec* as the terminal runs it; the saved row and the journal keep the command they have.

    Only the first element changes, and only as ``program_to_run`` says. A Claude member without a stored command is
    pinned too while ``MOBE_CLAUDE_EXECUTABLE`` names nothing, because the launcher reads that first.
    """

    if spec.harness not in INSTALL_PAGES:
        return spec
    if not spec.command:
        variable = os.environ.get("MOBE_CLAUDE_EXECUTABLE") if spec.harness == "claude" else None
        if not variable or shutil.which(variable) is not None:
            return spec
    found = program_to_run(spec.harness, spec.command)
    if found is None or (spec.command and found == spec.command[0]):
        return spec
    return replace(spec, command=(found, *(spec.command or ())[1:]))


def _start_command(harness: str, name: str, member: str | None) -> str:
    start = ["mobe", "agent", "start", harness, "--name", name]
    if member not in (None, name):
        start += ["--member", member]
    return shlex.join(start)


def settings_refused_text(reason: str, spec) -> str:
    """The fixed text of an Agent row for a refused setting; the start by hand names what to remove or to change."""

    return f"{reason} To see what to do, start it by hand: '{_start_command(spec.harness, spec.name, spec.member)}'."


def stop_then_start_text(harness: str, name: str, member: str | None) -> str:
    """What stopping and starting again costs, and the two commands."""

    return (
        "this stops every member of this Agent, clears their saved start settings, and the next start begins a new "
        f"conversation: run '{shlex.join(['mobe', 'agent', 'stop', name])}', then '{_start_command(harness, name, member)}'."
    )


def saved_program_gone_text(harness: str, name: str, member: str | None) -> str:
    """The refusal of a wrapper of the user's that is gone. It names no path, and no command replaces the program."""

    return (
        f"The saved {harness} program is gone. Put it back where it was, then start the Agent again yourself. "
        f"If you no longer use it, note first that {stop_then_start_text(harness, name, member)}"
    )


def missing_program(harness: str, command: object, spec=None) -> str | None:
    if harness not in INSTALL_PAGES or program_to_run(harness, command) is not None:
        return None
    if command and spec is not None and not _own_name(harness, command[0]):
        return saved_program_gone_text(harness, spec.name, spec.member)
    return (
        f"{harness} was not found. Install it first: {INSTALL_PAGES[harness]} . Then start the Agent again yourself. "
        "If it is installed, make sure the daemon's PATH contains it and restart the daemon."
    )


def require_program(harness: str, command: object, running: Callable[[], bool] = lambda: False, spec=None) -> None:
    text = missing_program(harness, command, spec)
    if text is not None and not running():
        raise DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, text)


def start_mark(app) -> int | None:
    """Taken before a start is tried, so that its refusal is not recorded over anything newer."""

    try:
        return app._lifecycle_manager.start_mark()
    except Exception as error:  # noqa: BLE001 - without a mark nothing is recorded for this start
        app._log("warn", "daemon", "harness.start.mark_unread", errorType=type(error).__name__)
        return None


def record_refused_start(app, row, error: Exception, since: int | None, operation_id: str | None = None) -> None:
    if getattr(error, "code", None) not in _RECORDED:
        return
    if since is None:
        app._log("warn", "daemon", "harness.start.refusal_unrecorded", actor=row.name, errorType="NoStartMark")
        return
    manager, agent = app._lifecycle_manager, app.agents.get(row.name)
    if manager is None or agent is None:
        return
    if row.model_binding is None:
        row = with_saved_choice(row, agent)
    try:
        target = replace(app._lifecycle_spec(row), expected_entity_token=agent.entity_token)
        operation = replace(LifecycleOperation.resume(operation_id or f"start-refused:{uuid4().hex}", target),
                            observed_entity_token=agent.entity_token)
        manager.record_refusal(operation, f"{error.code}: {error}", error.code, since)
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
    own = row.member in (None, row.name)
    asked = replace(row, model=None, model_provider=None) if own and row.model_binding is None else row
    try:
        check_model_choice(asked, agent)
        check_model_choice(row, agent)
    except DaemonRequestError as refusal:
        return refusal
    try:
        binding = status(app, agent, agent.uri if own else row.member).binding
        logical = binding is not None and isinstance(binding.configuration, LogicalConfiguration)
        return key_refusal(app, agent, row, logical=logical)
    except Exception as error:  # noqa: BLE001 - unreadable settings are left to the launcher
        app._log("warn", "daemon", "harness.restore.secrets_unread", actor=row.name,
                 errorType=type(error).__name__)
        return None


def _as_launched(app, row):
    """*row* with the start arguments saved on the Agent, as the restore launches it."""

    try:
        args, _agent, _stored = app._effective_harness_args(
            row.name, row.harness, row.args, ignore_stored=False, reject_invalid=False,
            **({"interactive_cwd": row.cwd} if row.harness == "pi" else {}),
        )
    except Exception as error:  # noqa: BLE001 - the restore merges them again and reports what is wrong there
        app._log("warn", "daemon", "harness.restore.args_unread", actor=row.name, errorType=type(error).__name__)
        return row
    return replace(row, args=args)


def wake_refused(app, row, wake_id: str, *, first: bool) -> bool:
    """Refuse the wake of a sleeping member for its settings; the program is asked about when the wake launches it.

    Only the *first* wake is recorded under its own id: the next message asks again, and adds nothing the Agent shows.
    """

    from mobe.core.app.terminals.members import member_may_run

    since = start_mark(app)
    refusal = _settings_refusal(app, _as_launched(app, row))
    if refusal is None or member_may_run(app, row):
        return False
    app._log("warn", "daemon", "harness.wake.start_refused", actor=row.name, harness=row.harness, code=refusal.code)
    record_refused_start(app, row, refusal, since, wake_id if first else None)
    return True


def restorable(app, row) -> bool:
    since = start_mark(app)
    refusal = _settings_refusal(app, _as_launched(app, row))
    if refusal is None:
        text = missing_program(row.harness, row.command, row)
        if text is None:
            return True
        refusal = DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, text)
    app._log("warn", "daemon", "harness.restore.start_refused", actor=row.name, harness=row.harness,
             code=refusal.code)
    record_refused_start(app, row, refusal, since)
    try:
        app.desired_state.mark_harness_failed(row.harness, row.name, row.member)
    except Exception as error:  # noqa: BLE001 - one row's bookkeeping must not stop the other restores
        app._log("warn", "daemon", "harness.restore.mark_failed_failed", actor=row.name,
                 errorType=type(error).__name__)
    return False
