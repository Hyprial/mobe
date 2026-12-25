"""End a program that runs in its terminal while this daemon does not look after it (#2951).

A stop, a deletion, a reset and a start that lost sight of its new terminal share this piece.
``end_member_program`` takes an Agent id and a member name and answers how many programs
surely ended, with ``problem`` when it is not sure that none is left.  ``launches`` names the
only launches it may touch.  There are three answers: ended, nothing was there, not confirmed.

- Only this home's own terminal host is asked.  A program is the member's own by the Agent
  id and member name mobe wrote on its terminal, with the host id and the launch id.  The
  number and birth time of its process are read once; the supervisor compares terminal,
  launch, number and birth time again inside its lock, right before the end.  What differs
  is left alone.  mobe never ends a program by its process number.
- hc ends it: "End the program: hangup, then terminate, then kill. Returns the observed
  result." (``terminal.kill`` in ``hc schema``, 0.1.22).  An address is one terminal "forever
  on this core", so it is never another terminal later.
- Two Codex terminals of different launches do not belong together; neither is ended.
- "Nothing was there" needs proof: no socket, or a refused connection to each one, as after
  a power cut.  A time-out or a refused permission proves nothing.
- A terminal whose holder died is "finished" at once and keeps its process number, while the
  program may go on.  Measured once on Linux with 0.1.22, holder killed: a program that
  ignores a hangup still ran after 0.2 seconds and was gone after 1.  Not measured: what
  ended it, a program that ignores more than a hangup, other systems.  Such a program is
  waited for, never signalled.
- That record stays, so its number may belong to another program later.  A process that began
  after ``finished_ms`` is not the one we look for; without that time it counts as the one.  ``_CLOCK_MARGIN_MS`` is 2 seconds: two
  clocks are read one after the other, Linux counts a start in steps of 10 ms, and a small
  correction of the clock may lie between.  Limit: a larger one forward can make a living
  program look ended.
- Such a record from before this computer started, by the same margin, is over, with a process
  number or without.  Its end counts, or its creation when hc gives no end: ``created_ms`` is
  required in ``hc schema``, ``finished_ms`` may be empty.  Process 1 gives the start of the
  computer (in a container: of the container, and earlier programs are gone there too).
  Without any of these times, as on Windows, the end is not confirmed.  hc allows an empty
  number; whether it ever leaves such a record was not measured.
- For the reasons in ``_HOST_ENDED`` the host itself knows that nothing runs any more; after
  a restart of the computer the old number says nothing.
- An end that was not confirmed stays in ``_unconfirmed_ends``: the host may forget the
  terminal, and the next stop must still not call the program ended.  It asks for every
  member of the Agent, listed or not.  A daemon restart forgets this; nothing stores it.
- A host of another protocol generation cannot be read here, and a stop does not switch it.
  Every pinned hc so far has generation 1.  The change that pins another one has to add the
  switch; until then only a restart of the computer helps, and the texts say so.
- A host that answers is never restarted, one that is gone is not started.  Only when the
  core is gone beside a living holder is it started, without the cleaning of a usual
  connection, which would end terminals of other members.  ``_ending_members`` keeps the
  member out of the cleaning by a start at the same time.
- ``StopPrograms`` is the view of one stop.  It knows the Agents as they were when the stop
  began, so a new Agent of the same name is not touched.  A program whose end is not
  confirmed keeps its own row and nothing else: the others are stopped, and the refusal names
  what was and what was not.  A step of the stop itself that fails still ends the whole stop.
- Limit: a start that begins after the check that nothing starts may put a new terminal in
  place, and this stop may end that one too.
- ``without_row`` finds programs of an Agent without a row, by the rule that connection
  uses.  It never starts the host.  When it cannot read the host, a stop that stopped
  something stays a success with a warning; one that stopped nothing is refused, and so are
  a deletion and a reset.
- Not covered here: a usual connection ends terminals of stopped members and of members without
  a row (#3022), and two failed starts end theirs without a check (#3023).
- agy has no terminal here: its adapter refuses every launch that is not headless.
- A program of an Agent id that is no longer registered is not found by a name.
- A terminal whose program has already ended is only a record.  It is removed, never
  counted, and the host is told to leave it when it is live after all.
- ``END_SECONDS`` is the time of one stop for all its programs, the wait for a start that
  holds the lock included; nothing waits when no program is found.  Beyond it come only the
  answers of the host, each with its own limit also after that time, and up to 5 seconds for a started core.  A
  host that did not answer is not asked again in the same stop.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    DaemonRequestError, hc_core_socket_path, ipc_errors, probe_process, process_birth_identity,
    process_exited_unreaped, process_start_ms, terminal_agents_supported,
)

from .client import HcClient, HcTransportError, nobody_listens

END_SECONDS = 10.0
_HOST_ENDED = frozenset({"server_stop", "host_shutdown", "stopped_by_restart"})
_CLOCK_MARGIN_MS = 2000
_WAY_OUT = "If you still see that program, close it, then stop it again. If that is still refused, restart the computer."
_RESTART = "If that is still refused, restart the computer."
_UNREADABLE = f"Not stopped: the terminal service cannot be checked. Wait a moment, then stop it again. {_RESTART}"
_NOT_LOOKED = (
    "The terminal service could not be checked for other programs of this stop. If you still see such a program, "
    f"wait a moment, then stop it again. {_RESTART}"
)
_UNCONFIRMED = f"Not stopped: it cannot be confirmed that the program has stopped. {_WAY_OUT}"
_REPLACED = "Not stopped: this Agent was created while the stop was under way. Stop it again."
_STILL_THERE = f"Not stopped: process {{0}} is still running. Wait a moment, then stop it again. {_WAY_OUT}"


@dataclass(frozen=True, slots=True)
class ProgramEnd:
    ended: int = 0
    problem: str | None = None
    unanswered: bool = False


def _nobody_answers(app: Any) -> bool:
    """No socket of the host, or only files left behind, as after a power cut."""
    core = hc_core_socket_path(app.mobe_home)
    try:
        paths = [path for path in core.parent.iterdir() if path == core or path.match("hc.holder.*.sock")]
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return all(nobody_listens(path) for path in paths)


def _silent(app: Any) -> bool:
    try:
        HcClient(hc_core_socket_path(app.mobe_home), timeout=1.0).hello()
    except HcTransportError:
        return True
    return False


def _has_ended(pid: int, birth: str | None) -> bool:
    if birth and process_exited_unreaped(pid, birth):
        return True
    try:
        probe_process(pid)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return bool(birth) and process_birth_identity(pid) not in (birth, None)


def _is_over(row: Any) -> bool:
    """The program of this terminal has ended, whoever may use its process number now."""
    if row.evidence is TerminalEvidence.PROGRAM_ENDED or row.lost_reason in _HOST_ENDED:
        return True
    if row.evidence is not TerminalEvidence.HOST_LOST:
        return False
    last, booted = row.finished_ms or row.created_ms, process_start_ms(1)
    if last and booted and last + _CLOCK_MARGIN_MS < booted:
        return True
    if not row.process_pid:
        return False
    if _has_ended(row.process_pid, process_birth_identity(row.process_pid)):
        return True
    began = process_start_ms(row.process_pid)
    return None not in (began, row.finished_ms) and began > row.finished_ms + _CLOCK_MARGIN_MS


def _wait_until_ended(programs: tuple[tuple[int, str], ...], seconds: float) -> list[int]:
    """The process numbers that are still there after *seconds*."""
    deadline = time.monotonic() + seconds
    while (left := [pid for pid, birth in programs if not _has_ended(pid, birth)]) and time.monotonic() < deadline:
        time.sleep(0.05)
    return left


def _programs(rows: list[Any]) -> tuple[tuple[int, str], ...] | None:
    """The process number and birth time of each terminal, or None when one cannot be matched."""
    found = []
    for row in rows:
        birth = process_birth_identity(row.process_pid) if row.process_pid else None
        if not (birth and row.launch_id and row.core_id
                and row.evidence in (TerminalEvidence.LIVE, TerminalEvidence.HOST_LOST)):
            return None
        found.append((row.process_pid, birth))
    if len({row.launch_id for row in rows if row.evidence is TerminalEvidence.LIVE}) > 1:
        return None
    return tuple(found)


def end_member_program(
    app: Any, agent_id: str, member: str, *, launches: frozenset[str | None] | None = None,
    seconds: float | None = None,
) -> ProgramEnd:
    """End what runs in the terminals of one member and see that it is gone."""
    from .members import member_supervisor

    who = (agent_id, member)
    unconfirmed = app.__dict__.setdefault("_unconfirmed_ends", {})
    ending = app.__dict__.setdefault("_ending_members", set())
    ending.add(who)
    try:
        earlier = tuple(program for program in unconfirmed.get(who, ()) if not _has_ended(*program))
        nothing_listed = ProgramEnd(problem=_STILL_THERE.format(earlier[0][0]) if earlier else None)
        if not terminal_agents_supported() or (
                getattr(app, "_member_terminal_supervisor", None) is None and _nobody_answers(app)):
            return nothing_listed
        return _end(app, member_supervisor(app), who, launches, earlier, nothing_listed,
                    time.monotonic() + (END_SECONDS if seconds is None else seconds))
    except Exception as error:  # noqa: BLE001 - one Agent that cannot be stopped does not end the stop of the others
        app._log("warn", "daemon", "member.terminal.end_failed", member=member,
                 errorType=type(error).__name__, error=str(error))
        return ProgramEnd(problem=_UNREADABLE)
    finally:
        ending.discard(who)


def _end(app: Any, supervisor: Any, who: tuple[str, str], launches: frozenset[str | None] | None,
         earlier: tuple[tuple[int, str], ...], nothing_listed: ProgramEnd, deadline: float) -> ProgramEnd:
    keys = tuple(MemberTerminalKey(*who, role) for role in ("tui", "app-server"))

    def seconds() -> float:
        return max(0.0, deadline - time.monotonic())

    def listed() -> list[Any] | None:
        rows = supervisor.member_roles_snapshot(keys)
        return None if rows is None else [
            row for row in rows if (launches is None or row.launch_id in launches) and not _is_over(row)]

    rows = listed()
    if rows is None:
        if _nobody_answers(app):
            return nothing_listed
        if nobody_listens(hc_core_socket_path(app.mobe_home)):
            try:
                supervisor.ensure_running(stop_seconds=seconds())
                rows = listed()
            except Exception as error:  # noqa: BLE001 - the answer below says that nothing could be read
                app._log("warn", "daemon", "member.terminal.unreadable", detail=str(error))
    if rows is None:
        return ProgramEnd(problem=_UNREADABLE, unanswered=_silent(app))
    if not rows:
        if _forget_ended(app, supervisor, keys, launches, seconds()):
            return ProgramEnd(problem=_UNCONFIRMED)
        return nothing_listed
    found = _programs(rows)
    if found is None:
        return ProgramEnd(problem=_UNCONFIRMED)
    programs = tuple(dict.fromkeys((*earlier, *found)))
    app._unconfirmed_ends[who] = programs
    live = [(row, birth) for row, (_, birth) in zip(rows, found, strict=True) if row.evidence is TerminalEvidence.LIVE]
    for row, birth in live:
        if not _stop_terminal(app, supervisor, row, birth, seconds()):
            return ProgramEnd(problem=_UNCONFIRMED)
    waiting = tuple(program for program in programs if not _has_ended(*program))
    if waiting and (left := _wait_until_ended(waiting, seconds())):
        return ProgramEnd(problem=_STILL_THERE.format(left[0]))
    app._unconfirmed_ends.pop(who, None)
    _forget_ended(app, supervisor, keys, launches, seconds())
    return ProgramEnd(ended=len(live))


def _forget_ended(app: Any, supervisor: Any, keys: tuple[MemberTerminalKey, ...],
                  launches: frozenset[str | None] | None, seconds: float) -> bool:
    """Remove the records of ended programs; True when a holder was lost meanwhile and its program may go on."""
    unsure = False
    for row in supervisor.member_roles_snapshot(keys) or ():
        if launches is not None and row.launch_id not in launches:
            continue
        if not _is_over(row):
            unsure |= row.evidence is TerminalEvidence.HOST_LOST
        else:
            try:
                supervisor.stop_member_terminal(row, ended_only=True, seconds=seconds)
            except (HcTransportError, RuntimeError, OSError) as error:
                app._log("info", "daemon", "member.terminal.record_left", member=row.key.member, error=str(error))
    return unsure


def _stop_terminal(app: Any, supervisor: Any, row: Any, birth: str, seconds: float) -> bool:
    """False when the terminal is another one now.  Any other failure is left to the wait for the process."""
    try:
        supervisor.stop_member_terminal(row, birth=birth, seconds=seconds)
    except (HcTransportError, OSError, RuntimeError) as error:
        app._log("warn", "daemon", "member.terminal.end_unclear", member=row.key.member, error=str(error))
        return not isinstance(error, RuntimeError)
    return True


def _starting(app: Any, agent: Any) -> bool:
    runtime, cells = getattr(app._harnesses, "actor", None), getattr(app, "_cell_reconcile_effects", None)
    return bool((runtime is not None and runtime.has_inflight_start(agent.actor))
                or (cells is not None and cells.launching_agent(agent.agent_id)))


class StopPrograms:
    """What one stop found out about programs the runtime does not say it runs."""

    def __init__(self, app: Any, agents: Iterable[Any] | None = None) -> None:
        self.app = app
        self.ended: list[str] = []
        self.unconfirmed: list[str] = []
        self.unreadable = False
        self._seconds = END_SECONDS
        self._unanswered = False
        self._agents = {agent.actor: agent.agent_id for agent in (app.agents.list() if agents is None else agents)}
        self._asked: set[tuple[str, str]] = set()

    def _replaced(self, agent: Any) -> bool:
        return self._agents.get(agent.actor) != agent.agent_id

    def _end(self, agent: Any, member: str, launches: frozenset[str | None] | None = None) -> bool:
        self._asked.add((agent.agent_id, member))
        begun = time.monotonic()
        end = (ProgramEnd(problem=_UNREADABLE) if self._unanswered
               else end_member_program(
                   self.app, agent.agent_id, member, launches=launches, seconds=self._seconds))
        self._unanswered |= end.unanswered
        self._seconds = max(0.0, self._seconds - (time.monotonic() - begun))
        if end.ended:
            self.ended.append(member)
        if end.problem:
            self._refuse(agent, member, end.problem)
        return end.problem is None

    def _refuse(self, agent: Any, member: str, problem: str) -> None:
        self.app._log("warn", "daemon", "member.terminal.end_unconfirmed", member=member, detail=problem)
        place = f"Agent {agent.actor}" if member == agent.actor else f"Agent {agent.actor}, member {member}"
        self.unconfirmed.append(f"{place}: {problem}")

    def before_row(self, spec: Any) -> bool:
        """End the program of a row about to be stopped; False when the row has to stay."""
        agent = self.app.agents.get(spec.name)
        runtime = getattr(self.app._harnesses, "actor", None)
        if spec.headless or spec.harness not in {"claude", "pi", "codex"} or agent is None or runtime is None:
            return True
        member = spec.member or spec.name
        if self._replaced(agent):
            self._refuse(agent, member, _REPLACED)
            return False
        status = runtime.read_harness(f"{spec.harness}:{member}")
        if (status is not None and status.running) or _starting(self.app, agent):
            return True
        return self._end(agent, member)

    def without_row(self, agents: Iterable[Any]) -> None:
        """End the programs these Agents run without a row; a host that cannot be read is only noted."""
        agents = [agent for agent in agents if not self._replaced(agent) and not _starting(self.app, agent)]
        self._unclaimed(agents)
        for agent in agents:
            for who in tuple(self.app.__dict__.get("_unconfirmed_ends", ())):
                if who[0] == agent.agent_id and who not in self._asked:
                    self._end(agent, who[1], frozenset())

    def _unclaimed(self, agents: list[Any]) -> None:
        from .members import member_supervisor

        if not terminal_agents_supported() or _nobody_answers(self.app):
            return
        kept = {(row.name, row.member or row.name) for row in self.app.desired_state.load().harnesses}
        for agent in agents:
            try:
                found = member_supervisor(self.app).unclaimed_members(agent.agent_id)
            except Exception as error:  # noqa: BLE001 - said below; what was stopped stays stopped
                self.app._log("warn", "daemon", "member.terminal.end_failed", error=str(error))
                found = None
            if found is None:
                self.unreadable = True
                self.app._log("warn", "daemon", "member.terminal.unreadable", detail=_UNREADABLE)
                if _silent(self.app):
                    return
                continue
            for name, launches in found.items():
                if (agent.actor, name) not in kept and (agent.agent_id, name) not in self._asked:
                    self._end(agent, name, launches)

    def stop_result(self, removed: list[str]) -> dict[str, Any]:
        """What the stop adds to its result; refuses when an end is not confirmed or nothing is known."""
        stopped = list(dict.fromkeys((*removed, *self.ended)))
        if self.unconfirmed:
            done = f"Stopped: {', '.join(stopped)}. " if stopped else ""
            raise DaemonRequestError(ipc_errors.HARNESS_IO_FAILED, done + " ".join(self.unconfirmed))
        if self.unreadable and not stopped:
            raise DaemonRequestError(ipc_errors.HARNESS_IO_FAILED, _UNREADABLE)
        return {**({"endedPrograms": self.ended} if self.ended else {}),
                **({"warnings": [_NOT_LOOKED]} if self.unreadable else {})}



def end_agent_programs(app: Any, agent: Any, again: str, programs: StopPrograms | None = None) -> str | None:
    """Before an Agent is deleted or reset: end what the runtime does not say it runs, or say what is not sure.

    *again* is what the user does once more when the terminal service cannot be read.
    """
    if programs is None and _starting(app, agent):
        return f"The Agent is starting. Wait until that has ended, then {again} again."
    programs = programs or StopPrograms(app, (agent,))
    for spec in app.desired_state.load().harnesses_to_stop():
        if spec.name == agent.actor:
            programs.before_row(spec)
    programs.without_row((agent,))
    if programs.unreadable and not programs.unconfirmed:
        return f"The terminal service cannot be checked. Wait a moment, then {again} again. {_RESTART}"
    return " ".join(programs.unconfirmed) or None
