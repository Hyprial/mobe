"""The saved row of a member that is not the Agent's own, around a start of its program.

The row is written as running, with its model, before the program starts: the program takes the row's resource
token when it starts, so a write afterwards would make it a stale launch, and a restart while the old program's end
was seen first would leave the row stopped. The write happens only while the row and its token are as read. When
only the status moved, the old program's end was just saved (a user's stop removes the row), so the row is read and
written again; otherwise the member does not start. A row with no resource token holds no start to make stale: it is
written as it is, and put back only while it still reads as written.

A start that fails first ends the new program and sees that no launch and no terminal of the member is left, then
puts the row back with its old token, which the pending confirmation of an ended program still holds. A user's stop
during the start stays. When the end cannot be seen, the row stays running: a stopped row over a live program would
be neither told of messages nor taken back by a new daemon. A start that a stop overtook ends its program the same
way, also when it had no row to write.

The wait for readiness is taken in slices, so a start that was overtaken lets go. Only a call that really waited its
slice is asked again: an answer that came at once is the answer.

What may still run is looked for in the launcher calls and, for a member that runs in a terminal, in both of its
terminals (``tui`` and Codex's ``app-server``). A home with no terminal host has no terminal; a host that does not
answer may have one.
"""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from typing import Any

from mobe.core.app.composition.cells.member_rows.rows import _desired_row, _log
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence

MEMBER_CHANGED = "MEMBER_CHANGED"
READY_SLICE_SECONDS = 0.5
TERMINAL_HARNESSES = frozenset({"claude", "pi", "codex", "agy"})
TERMINAL_ROLES = ("tui", "app-server")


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
        if wanted == read:
            return keep_row
        if token is None:
            return _write_without_token(app, intent, read, wanted)
        written = write(read, token, wanted)
        if written is not None:
            return partial(write, wanted, written.resource_token, read, written.previous)
        fresh = _desired_row(app, intent.agent_id, intent.fence.member)
        if fresh is None or replace(fresh, status=row.status) != row:
            break
        read = fresh
    return None


def _write_without_token(app: Any, intent: Any, read: Any, wanted: Any) -> Callable[[], None]:
    app.desired_state.upsert_harness(wanted)

    def undo() -> None:
        if _desired_row(app, intent.agent_id, intent.fence.member) == wanted:
            app.desired_state.upsert_harness(read)

    return undo


def wait_until_ready(
    harnesses: Any, kind: str, agent_actor: str, member: str, stale: Callable[[], bool],
) -> bool:
    deadline = time.monotonic() + (harnesses.actor.start_timeout or 0.0)
    while True:
        began = time.monotonic()
        piece = max(0.0, min(READY_SLICE_SECONDS, deadline - began))
        if harnesses.wait_ready(kind, agent_actor, piece, member=member):
            return True
        now = time.monotonic()
        if stale() or now - began < piece * 0.8 or now >= deadline:
            return False


def has_terminal(launch_spec: Any) -> bool:
    return not launch_spec.headless and launch_spec.harness in TERMINAL_HARNESSES


def give_up_start(
    app: Any, intent: Any, harnesses: Any, agent_actor: str, launch_spec: Any,
    undo: Callable[[], None], *, overtaken: bool = False, wait: float | None = None,
) -> bool:
    """End what a start left, and put the row back only when nothing of it is left. ``False``: that was not seen."""

    if undo is keep_row and not overtaken:
        return True
    try:
        harnesses.remove(launch_spec.harness, agent_actor, member=launch_spec.member)
        detail = whats_left(
            app, intent, harnesses, agent_actor, launch_spec.harness, launch_spec.member,
            terminal=has_terminal(launch_spec), wait=wait)
        if detail is None:
            undo()
            return True
    except Exception as error:  # noqa: BLE001 - an end that cannot be seen keeps the row running
        detail = f"{type(error).__name__}: {error}"[:300]
    _log(app, "warn", "cell.reconcile.member.failed_start_left", cell_id=intent.fence.cell_id,
         member=intent.fence.member, error=detail)
    return False


def whats_left(
    app: Any, intent: Any, harnesses: Any, agent_actor: str, kind: str | None, member: str, *,
    terminal: bool = True, wait: float | None = None,
) -> str | None:
    """What may still run of this member after its removal, or ``None``. ``wait`` bounds the wait for late calls."""

    limit = harnesses.actor.start_timeout if wait is None else wait
    left = harnesses.await_starts_ended((agent_actor,), kind, timeout=limit)
    if left:
        return f"still starting: {', '.join(left)}"
    if not terminal:
        return None
    from mobe.core.app.terminals.members import member_supervisor

    supervisor = member_supervisor(app)
    rows = supervisor.member_roles_snapshot(
        tuple(MemberTerminalKey(intent.agent_id, member, role) for role in TERMINAL_ROLES))
    if rows is None:
        return None if supervisor.core_absent() else "its terminal may still run"
    ended = (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST)
    return "its terminal may still run" if any(item.evidence not in ended for item in rows) else None
