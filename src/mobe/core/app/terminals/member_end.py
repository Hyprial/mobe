"""End a program that runs in its terminal while this daemon does not look after it (#2951).

A stop, a deletion and a start that lost sight of its new terminal share this piece.
``end_member_program`` takes an Agent id and a member name and answers how many programs
surely ended, with ``problem`` when it is not sure that none is left.  ``launch_id`` narrows
it to one launch.

- Only this home's own terminal host is asked.  A program is the member's own by the Agent
  id and member name mobe wrote on its terminal, with the host id and the launch id.  Its
  process number and birth time are read, and once more right before the end, to know
  afterwards that this very process is gone.  When one is missing or differs, nothing ends.
- hc ends a program with a hangup first and with harder means later.
- An end that was not confirmed stays in ``_unconfirmed_ends``: the host may forget the
  terminal, and the next stop must still not call the program ended.
- A host that is gone is not started.  One that does not answer is started once.  Its
  connection ends the terminals no row claims; ``_ending_members`` keeps the member that is
  being stopped out of that, because its end has to be seen.
- ``end_unclaimed_programs`` finds programs of an Agent without a row, by the rule that
  connection uses.  It never starts the host.  A program of an Agent id that is no longer
  registered is not found by a name, not even when a new Agent has that name.
- ``END_SECONDS`` is the only wait; nothing waits when no program is found.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    DaemonRequestError, hc_core_socket_path, ipc_errors, probe_process, process_birth_identity,
    process_exited_unreaped, terminal_agents_supported,
)

from .client import HcTransportError, probe_socket_alive

END_SECONDS = 10.0
_WAY_OUT = "If you still see that program, close it, then stop it again. If that is still refused, restart the computer."
_UNREADABLE = "Not stopped: the terminal service cannot be checked. Make sure it works, then stop it again."
_UNCONFIRMED = f"Not stopped: it cannot be confirmed that the program has stopped. {_WAY_OUT}"
_STILL_THERE = f"Not stopped: process {{0}} is still running. Wait a moment, then stop it again. {_WAY_OUT}"


@dataclass(frozen=True, slots=True)
class ProgramEnd:
    ended: int = 0
    problem: str | None = None


def _sockets(app: Any) -> list[Any]:
    core = hc_core_socket_path(app.mobe_home)
    return [path for path in (core, *core.parent.glob("hc.holder.*.sock")) if path.exists()]


def _nobody_answers(app: Any) -> bool:
    """No socket of the host, or only files left behind, as after a power cut."""
    return not any(probe_socket_alive(path) for path in _sockets(app))


def _has_ended(pid: int, birth: str) -> bool:
    if process_exited_unreaped(pid, birth):
        return True
    try:
        probe_process(pid)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return process_birth_identity(pid) not in (birth, None)


def _wait_until_ended(programs: tuple[tuple[int, str], ...]) -> list[int]:
    """The process numbers that are still there after ``END_SECONDS``."""
    deadline = time.monotonic() + END_SECONDS
    while (left := [pid for pid, birth in programs if not _has_ended(pid, birth)]) and time.monotonic() < deadline:
        time.sleep(0.05)
    return left


def _programs(rows: list[Any]) -> tuple[tuple[int, str], ...] | None:
    """The process number and birth time of each terminal, or None when one cannot be matched."""
    found = []
    for row in rows:
        birth = process_birth_identity(row.process_pid) if row.process_pid else None
        if not (birth and row.launch_id and row.core_id and row.evidence is TerminalEvidence.LIVE):
            return None
        found.append((row.process_pid, birth))
    return tuple(found)


def end_member_program(app: Any, agent_id: str, member: str, *, launch_id: str | None = None) -> ProgramEnd:
    """End what runs in the terminals of one member and see that it is gone."""
    from .members import member_supervisor

    who = (agent_id, member)
    unconfirmed = app.__dict__.setdefault("_unconfirmed_ends", {})
    earlier = tuple(program for program in unconfirmed.pop(who, ()) if not _has_ended(*program))
    if earlier:
        unconfirmed[who] = earlier
    nothing_listed = ProgramEnd(problem=_STILL_THERE.format(earlier[0][0]) if earlier else None)
    if not terminal_agents_supported():
        return nothing_listed
    if getattr(app, "_member_terminal_supervisor", None) is None and _nobody_answers(app):
        return nothing_listed
    ending = app.__dict__.setdefault("_ending_members", set())
    ending.add(who)
    try:
        return _end(app, member_supervisor(app), who, launch_id, earlier, nothing_listed)
    except (HcTransportError, RuntimeError, OSError) as error:
        app._log("warn", "daemon", "member.terminal.end_failed", member=member, error=str(error))
        return ProgramEnd(problem=_UNREADABLE)
    finally:
        ending.discard(who)


def _end(app: Any, supervisor: Any, who: tuple[str, str], launch_id: str | None,
         earlier: tuple[tuple[int, str], ...], nothing_listed: ProgramEnd) -> ProgramEnd:
    keys = tuple(MemberTerminalKey(*who, role) for role in ("tui", "app-server"))

    def running() -> list[Any] | None:
        rows = supervisor.member_roles_snapshot(keys)
        return None if rows is None else [
            row for row in rows if row.evidence in (TerminalEvidence.LIVE, TerminalEvidence.UNKNOWN)
            and launch_id in (None, row.launch_id)]

    rows = running()
    if rows is None:
        if supervisor.core_absent() or (_sockets(app) and _nobody_answers(app)):
            return nothing_listed
        supervisor.ensure_running()
        rows = running()
    if rows is None:
        return ProgramEnd(problem=_UNREADABLE)
    if not rows:
        return nothing_listed
    programs = _programs(rows)
    if programs is None or running() != rows or _programs(rows) != programs:
        return ProgramEnd(problem=_UNCONFIRMED)
    programs = tuple(dict.fromkeys((*earlier, *programs)))
    app._unconfirmed_ends[who] = programs
    for row in rows:
        _stop_terminal(app, supervisor, row)
    if left := _wait_until_ended(programs):
        return ProgramEnd(problem=_STILL_THERE.format(left[0]))
    app._unconfirmed_ends.pop(who, None)
    return ProgramEnd(ended=len(rows))


def _stop_terminal(app: Any, supervisor: Any, row: Any) -> None:
    """The host may refuse to forget a terminal whose program still ends; the wait decides."""
    try:
        supervisor.stop_member_terminal(row)
    except HcTransportError as error:
        app._log("warn", "daemon", "member.terminal.end_unclear", member=row.key.member, error=str(error))


def _starting(app: Any, agent: Any) -> bool:
    runtime, cells = getattr(app._harnesses, "actor", None), getattr(app, "_cell_reconcile_effects", None)
    return bool((runtime is not None and runtime.has_inflight_start(agent.actor))
                or (cells is not None and cells.launching_agent(agent.agent_id)))


def _refuse(end: ProgramEnd) -> None:
    if end.problem:
        raise DaemonRequestError(ipc_errors.HARNESS_IO_FAILED, end.problem)


def end_unwatched_program(app: Any, spec: Any) -> list[str]:
    """Before a row is stopped: end its program unless the runtime says that it runs or starts."""
    agent = app.agents.get(spec.name)
    runtime = getattr(app._harnesses, "actor", None)
    if spec.headless or spec.harness not in {"claude", "pi", "codex"} or agent is None or runtime is None:
        return []
    member = spec.member or spec.name
    status = runtime.read_harness(f"{spec.harness}:{member}")
    if (status is not None and status.running) or _starting(app, agent):
        return []
    end = end_member_program(app, agent.agent_id, member)
    _refuse(end)
    return [member] if end.ended else []


def end_unclaimed_programs(app: Any, agent: Any) -> list[str]:
    """End the programs of this Agent that run without a row; their members."""
    from .members import member_supervisor

    if not terminal_agents_supported() or _nobody_answers(app) or _starting(app, agent):
        return []
    names = member_supervisor(app).unclaimed_members(agent.agent_id)
    if names is None:
        raise DaemonRequestError(ipc_errors.HARNESS_IO_FAILED, _UNREADABLE)
    ends = [(name, end_member_program(app, agent.agent_id, name)) for name in names]
    for _, end in ends:
        _refuse(end)
    return [name for name, end in ends if end.ended]
