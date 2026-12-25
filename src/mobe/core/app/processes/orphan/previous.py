# A start ends what an earlier daemon left of the same member before it launches (#2827).
# - The registry cannot tell a background program from a terminal whose stop failed: both rows look the same. Two
#   facts can: whether the process has a controlling terminal, and whether mobe's terminal service has its pid. mobe
#   starts background programs on pipes; as a daemon it has no terminal that they could inherit.
#   | terminal   | the service has the pid | it does not       | it does not answer |
#   | no         | not asked: ended        | not asked: ended  | not asked: ended   |
#   | yes        | left to the connector   | nothing starts    | nothing starts     |
#   | not known  | left to the connector   | ended             | nothing starts     |
# - Only a process whose pid and birth marker both match is ever ended. A marker that can be compared and differs
#   proves that the old program is gone, and that process is left alone. Without pid or marker nothing starts;
#   maintenance drops such a row after 60 seconds, so that a later start works.
# - A live terminal without a pid makes the service's list incomplete, which counts as no answer.
# - The service is started when it is not there, but only when a row needs it: after an update of a computer that
#   never opened a terminal, it would otherwise never answer.
# - A program is forced only after it had STOP_SECONDS to end by itself. When a start already waited, those seconds
#   are missing; then it is asked to end, the start is refused as "running", and the next start finds it gone or
#   gives it the full time.
# - The wait and the question run on the caller, a start thread. Each look is one short command of the custody lane.
# - Only claude and codex led their own group in 0.5.6; the others get the signal alone. A group that outlives its
#   leader counts as running only after this step signalled it.
# - Maintenance used to end a terminal that had been taken back after a failed stop and a restart. It now leaves a
#   program in a terminal alone while the restore runs, while it is the very process the member uses, and while the
#   member is meant to run and nothing is in use: the next start asks the service then. It still ends the program
#   when the member uses another one, or when the user stopped the Agent. No row is dropped while its program lives.
"""Ending the programs that an earlier daemon left behind, before a new one starts."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from mobe.core.runtime.ports import PreviousProgramRemains
from mobe.kernel import (
    ProcessLivenessProbeError,
    ProcessLivenessState,
    has_controlling_terminal,
    kill_leaderless_process_group,
    leads_own_process_group,
    process_exited_unreaped,
    process_group_is_empty,
    terminate_fenced_process,
)

from .models import PreviousProgram, TerminalAnswer, _OrphanEntry

if TYPE_CHECKING:
    from ..orphan_processes import OrphanProcessRegistry

Signal = Literal["term", "kill"]
Look = Callable[[Signal | None, TerminalAnswer | None], tuple[PreviousProgram, ...]]
STOP_SECONDS = 8.0
FORCE_SECONDS = 2.0
_POLL_SECONDS = 0.05


class TerminalPrograms:
    """What mobe's terminal service and the desired state say about programs in terminals."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._left: set[str] = set()

    def ask(self) -> TerminalAnswer:
        """The pids of all live terminals; starts the service when it is not there."""

        from mobe.core.app.terminals.members import member_supervisor

        try:
            records = member_supervisor(self._app).ensure_running().terminal_list(all=True)
        except Exception as error:  # noqa: BLE001 - whatever failed, the service did not answer
            self._app._log("warn", "daemon", "harness.orphan.terminals_unread", errorType=type(error).__name__)
            return TerminalAnswer(None)
        pids = {record.pid for record in records if record.state == "live"}
        return TerminalAnswer(None if None in pids else frozenset(pids))

    def kept(self, entry: _OrphanEntry) -> bool:
        """Whether maintenance must leave this program alone, should it run in a terminal."""

        if not self._app._restore_done.is_set():
            return True
        member = entry.harness_id.partition(":")[2]
        harnesses = self._app._harnesses
        in_use = [row["pid"] for row in (harnesses.status() if harnesses is not None else ())
                  if row["running"] and row["id"].partition(":")[2] == member]
        if in_use:
            return entry.pid in in_use or None in in_use
        wanted = any(row.status == "running" and (row.member or row.name) == member
                     for row in self._app.desired_state.load().harnesses)
        if wanted and entry.orphan_id not in self._left and time.monotonic() >= self._app._restore_deadline:
            self._left.add(entry.orphan_id)
            self._app._log("warn", "daemon", "harness.orphan.left_for_next_start", harness_id=entry.harness_id,
                           pid=entry.pid)
        return wanted


def end_previous_programs(
    look: Look, stopping: Callable[[], bool], terminals: TerminalPrograms | None, *, waited: float = 0.0
) -> tuple[str, ...]:
    """Stop, then force; the notices name each program that had to be forced."""

    answer = None
    remaining = look(None, answer)
    if any(program.reason == "ask" for program in remaining):
        answer = TerminalAnswer(None) if terminals is None else terminals.ask()
    forced: tuple[PreviousProgram, ...] = ()
    left = max(0.0, STOP_SECONDS + FORCE_SECONDS - waited)
    signals: tuple[tuple[Signal, float], ...] = (("term", min(STOP_SECONDS, left)),)
    if left > STOP_SECONDS:
        signals = (*signals, ("kill", left - STOP_SECONDS))
    for signal, seconds in signals:
        if remaining:
            forced = remaining if signal == "kill" else ()
            remaining = look(signal, answer)
        deadline = time.monotonic() + seconds
        while remaining and time.monotonic() < deadline:
            for program in remaining:
                if program.reason != "running":
                    raise PreviousProgramRemains(program.harness_id, program.pid, program.reason)
            if stopping():
                raise RuntimeError("mobe is stopping; the Agent was not started")
            time.sleep(_POLL_SECONDS)
            remaining = look(None, answer)
    if remaining:
        raise PreviousProgramRemains(remaining[0].harness_id, remaining[0].pid, remaining[0].reason)
    return tuple(
        f"The previous program ({program.harness_id.partition(':')[0]}, process {program.pid}) did not end normally: "
        "it did not react for 8 seconds, so mobe forced it to end. Work it had not saved is lost."
        for program in forced)


def look_at_previous(
    registry: OrphanProcessRegistry, harness_id: str, signal: Signal | None, answer: TerminalAnswer | None
) -> tuple[PreviousProgram, ...]:
    """Programs of this member that still count, after sending ``signal`` to the recognised ones."""

    member = harness_id.partition(":")[2]
    found = []
    for entry in registry.ownerless_entries():
        if entry.harness_id.partition(":")[2] == member:
            reason = _judge(registry, entry, signal, answer)
            if reason is not None:
                found.append(PreviousProgram(entry.harness_id, entry.pid, reason))
    return tuple(found)


def _judge(
    registry: OrphanProcessRegistry, entry: _OrphanEntry, signal: Signal | None, answer: TerminalAnswer | None
) -> str | None:
    """Why this row holds a start back, or ``None`` when it does not."""

    pid, marker = entry.pid, entry.marker
    if pid is None or marker is None:
        return "unidentified"
    signalled = entry.orphan_id in registry.ending
    try:
        state = registry.probe_identity(pid, marker).state
        exited = state is ProcessLivenessState.ALIVE and process_exited_unreaped(pid, marker)
        grouped = leads_own_process_group(pid)
        if (state is ProcessLivenessState.DEAD or exited and not grouped
                or (exited or signalled) and process_group_is_empty(pid)):
            registry.retire_previous(entry)
            return None
        if state is not ProcessLivenessState.ALIVE or exited:
            if signalled and signal == "kill":
                registry.ending[entry.orphan_id] = signal
                kill_leaderless_process_group(pid, marker, grace_seconds=0)
            return "running" if signalled else "unidentified"
        terminal = has_controlling_terminal(pid)
        if terminal is not False:
            if answer is None:
                return "ask"
            if answer.pids is None:
                return "no-answer"
            if pid in answer.pids:
                return None
            if terminal:
                return "other-terminal"
        if signal is not None:
            registry.ending[entry.orphan_id] = signal
            terminate_fenced_process(pid, birth_marker=marker, process_group=grouped, force=signal == "kill")
        return "running"
    except (ProcessLivenessProbeError, OSError):
        return "unidentified"


def left_to_terminal(registry: OrphanProcessRegistry, entry: _OrphanEntry) -> bool:
    """Whether maintenance must not end the program of this row."""

    terminals = registry.terminals
    return (terminals is not None and entry.pid is not None and has_controlling_terminal(entry.pid) is not False
            and terminals.kept(entry))


def custody_beside_terminals(app: Any) -> Callable[..., Any]:
    """The custody authority of a daemon, which also knows the programs in terminals."""

    from ..orphan_processes import OrphanProcessAuthority

    return partial(OrphanProcessAuthority, terminals=TerminalPrograms(app))
