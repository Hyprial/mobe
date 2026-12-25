"""The saved row of a member that is not the Agent's own, around a start of its program.

The row is written as running, with its model, before the program starts: the program takes the row's resource
token when it starts, so a write afterwards would make it a stale launch, and a restart while the old program's end
was seen first would leave the row stopped. The write happens only while the row and its token are as read. When
only the status moved, the old program's end was just saved (a user's stop removes the row), so the row is read and
written again; otherwise the member does not start.

A start that fails first ends the new program and sees that no launch and no terminal of the member is left, then
puts the row back with its old token, which the pending confirmation of an ended program still holds. A user's stop
during the start stays. When the end cannot be seen, the row stays running: a stopped row over a live program would
be neither told of messages nor taken back by a new daemon.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from typing import Any

from mobe.core.app.composition.cells.member_rows.rows import _desired_row, _log
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence

MEMBER_CHANGED = "MEMBER_CHANGED"


def changed_detail(intent: Any) -> str:
    return (f"{intent.fence.member} was not started: it was stopped or changed while this start was being prepared. "
            "The next check reads its new state; to start it now, start the member again.")


def keep_row() -> None:
    """There is no saved row to put back."""


@contextmanager
def given_up_on_error(give_up: Callable[[], None]) -> Iterator[None]:
    try:
        yield
    except BaseException:
        give_up()
        raise


def save_as_running(app: Any, intent: Any, row: Any | None, launch_spec: Any) \
        -> Callable[[], None] | None:
    """Save the member as running, with its model, before its program starts.

    Returns what puts the row and its token back, for a start that fails: it does nothing once the user stopped or
    removed the member. ``None`` means the row moved, and the member must not start.
    """

    from mobe.core.app.terminals.members import launch_resource_token

    desired = getattr(app, "desired_state", None)
    write = getattr(desired, "replace_harness_if_unchanged", None)
    if row is None or row.harness != launch_spec.harness or not callable(write):
        return keep_row
    model = row.model if launch_spec.model_binding is not None else launch_spec.model
    read = row
    for _ in range(3):
        token = launch_resource_token(desired.load(), read)
        wanted = replace(read, status="running", model=model)
        if token is None or wanted == read:
            return keep_row
        written = write(read, token, wanted)
        if written is not None:
            return partial(write, wanted, written.resource_token, read, written.previous)
        fresh = _desired_row(app, intent.agent_id, intent.fence.member)
        if fresh is None or replace(fresh, status=row.status) != row:
            break
        read = fresh
    return None


def give_up_start(
    app: Any, intent: Any, harnesses: Any, agent_actor: str, launch_spec: Any,
    undo: Callable[[], None],
) -> None:
    """End what a failed start left, and put the row back only when nothing of it is left."""

    if undo is keep_row:
        return
    try:
        harnesses.remove(launch_spec.harness, agent_actor, member=launch_spec.member)
        left = harnesses.await_starts_ended(
            (agent_actor,), launch_spec.harness, timeout=harnesses.actor.start_timeout)
        if not left and _no_terminal_left(app, intent, launch_spec):
            undo()
            return
        detail = f"still starting: {', '.join(left)}" if left else "its terminal may still run"
    except Exception as error:  # noqa: BLE001 - an end that cannot be seen keeps the row running
        detail = f"{type(error).__name__}: {error}"[:300]
    _log(app, "warn", "cell.reconcile.member.failed_start_left", cell_id=intent.fence.cell_id,
         member=intent.fence.member, error=detail)


def _no_terminal_left(app: Any, intent: Any, launch_spec: Any) -> bool:
    if launch_spec.headless or launch_spec.harness not in {"claude", "pi", "codex", "agy"}:
        return True
    from mobe.core.app.terminals.members import member_supervisor

    rows = member_supervisor(app).member_snapshot(MemberTerminalKey(intent.agent_id, launch_spec.member, "tui"))
    ended = (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST)
    return rows is not None and all(item.evidence in ended for item in rows)
