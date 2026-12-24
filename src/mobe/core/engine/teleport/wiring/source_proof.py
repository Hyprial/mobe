# Decision record (file header; no inline comments by repository rule):
# - The rule: yes only when every program this member is known to have had is
#   proven ended, and at least one is known.  Absence of information is no.  A
#   wrong yes leaves one session with two running agents.
# - One proof serves a whole move, a dry run too.  It and its watch begin in the
#   preflight and end with the move, so a program that was replaced while the
#   target prepared or the routines drained must be proven ended as well.
# - A program is known by pid and birth identity.  Identities come from every
#   hc row whatever its evidence, from the connector's watch (the processes the
#   stop really stops, and launches that finish meanwhile), and from programs
#   an earlier attempt could not prove ended.
# - An empty list, an unreachable core or a row that disappears clears nothing:
#   holders keep programs running without their core, and a restarted core may
#   list nothing.  A row without a pid stays unidentified and means no, and so
#   does a program that is alive but whose birth identity cannot be read.
# - A program that is already gone when first seen, with an empty group, counts
#   as an ended one.  Its pid is not kept: it has no birth identity to tell it
#   from the next process with that pid.  The same holds for a row that hc
#   reports as ended while another process has its pid.
# - A program first seen in a row that is not live may be another process with a
#   reused pid.  It still means no, but the user is told to look at it, not to
#   end it.
# - A program has ended when its pid is gone, or was reused, or is an unreaped
#   zombie, and its process group is empty.  hc starts a program as the leader
#   of its own group, so the group id is the pid.  A pid is not reused while a
#   group with that id exists, so a different birth identity also proves the
#   group empty.  A live program that does not lead its group cannot be proven
#   ended, and starting it again changes nothing; on a system without process
#   groups that is every program.  Every move checks the group again, also of a
#   program remembered from an earlier attempt: what is remembered is the
#   program, not that its group was fine.
# - A pid that may not be signalled belongs to another user.  A different birth
#   identity still proves ours ended; the same or an unreadable one does not.
# - Not carried over to the next attempt, on purpose: a row without a pid and a
#   launch in flight are read again from hc and the connector.  A failed launch
#   and a missing pid whose row is gone name no program, so remembering them
#   would refuse every later move.
# - ``*_group_has_live_members`` answers ``None`` for an unreadable table and
#   for an empty group alike; the existence probe runs first to tell the empty
#   group apart, and after it ``None`` means no.  Both readers are asked in
#   turn; the one whose process table this machine lacks has no answer.
# - Known escape: a child that moved itself to another group or session is not
#   seen.  It can outlive a yes.
# - Known limit: a program that did not lead its group and ended between two
#   attempts leaves nothing to check, so a child it left is not seen either.
# - Known limit: hc keeps the row of a Claude or Pi terminal whose host was
#   lost (a reboot, a dead holder), and neither a new start nor a stop removes
#   it.  If that row has no pid, or its pid now belongs to another process, every
#   move is refused until the row is gone, although nothing of the agent is left.
# - A lost or ended row is removed only after its program is proven ended, so a
#   refused attempt does not destroy the evidence the next attempt needs.
# - ``admit`` refuses before anything is stopped.  It wants every program the
#   member needs (``roles``) live, because the identity of a program that ended
#   earlier is stored nowhere.
"""Proof that every known program of a terminal member has ended."""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from shlex import quote
from typing import Any

from mobe.core.engine.teleport.source import SourceRefusal
from mobe.core.runtime.ports.interface import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    HarnessLaunchSpec,
    ProcessLivenessProbeError,
    ProcessLivenessState,
    darwin_group_has_live_members,
    leads_own_process_group,
    linux_group_has_live_members,
    probe_process,
    probe_process_group_or_pid,
    process_birth_identity,
    process_exited_unreaped,
)

TERMINAL_QUIESCE_SECONDS = 15.0
TERMINAL_QUIESCE_POLL_SECONDS = 0.05

Program = tuple[int, str]


def start_command(spec: HarnessLaunchSpec) -> str:
    """The command that resumes this member from its kept launch row."""

    command = f"mobe agent start {spec.harness} --name {quote(spec.name)}"
    if spec.member and spec.member != spec.name:
        command += f" --member {quote(spec.member)}"
    if spec.headless:
        command += " --headless"
    return f"`{command}`"


def _birth(pid: int) -> str | None:
    try:
        return process_birth_identity(pid) or None
    except OSError:
        return None


def _group_ended(pid: int) -> bool:
    try:
        if probe_process_group_or_pid(pid).state is ProcessLivenessState.DEAD:
            return True
    except ProcessLivenessProbeError:
        pass
    for has_live_members in (linux_group_has_live_members, darwin_group_has_live_members):
        try:
            live = has_live_members(pid)
        except OSError:
            continue
        if live is not None:
            return not live
    return False


def program_ended(pid: int, birth: str | None) -> bool:
    """Whether this exact program and its process group are proven gone."""

    other_user = False
    try:
        probe_process(pid)
    except ProcessLookupError:
        return _group_ended(pid)
    except PermissionError:
        other_user = True
    except OSError:
        return False
    current = _birth(pid)
    if birth is None or current is None:
        return False
    if current != birth:
        return True
    if other_user:
        return False
    try:
        return process_exited_unreaped(pid, birth) and _group_ended(pid)
    except OSError:
        return False


def _exists(pid: int) -> bool:
    try:
        probe_process(pid)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _supervisor(app: Any) -> Any | None:
    supervisor = getattr(app, "_member_terminal_supervisor", None)
    if supervisor is not None:
        return supervisor
    supervisor_for = getattr(
        getattr(app, "_member_terminal_connector", None), "supervisor_for", None
    )
    if supervisor_for is None:
        return None
    try:
        return supervisor_for(app)
    except Exception:
        return None


class TerminalProof:
    """What one move knows about the programs of one member."""

    def __init__(
        self,
        app: Any,
        spec: HarnessLaunchSpec,
        known: Mapping[Program, bool] | None = None,
        roles: tuple[str, ...] = ("tui",),
    ) -> None:
        self.spec = spec
        self.programs: dict[Program, bool] = dict(known or {})
        self.stopping = False
        self._app = app
        self._roles = roles
        self._member = spec.member or spec.name
        self._saw_ended = False
        self._unidentified = False
        self._shares_group = False
        self._group_checked: set[Program] = set()
        self._launching = False
        self._launch_failed = False
        self._seen: set[tuple[Any, ...]] = set()
        self._read_watch: Any = None
        self._supervisor = _supervisor(app)
        agent = app.agents.get(spec.name)
        agent_id = getattr(agent, "agent_id", None)
        self._keys = (
            ()
            if not agent_id
            else (
                MemberTerminalKey(agent_id, self._member, "tui"),
                MemberTerminalKey(agent_id, self._member, "app-server"),
            )
        )
        for (pid, birth), sure in self.programs.items():
            if sure and _birth(pid) == birth:
                self._check_group(pid, birth, birth)

    @contextmanager
    def watching(self) -> Iterator[None]:
        """Collect the programs this member runs or launches until the exit."""

        connector = getattr(self._app, "_member_terminal_connector", None)
        watch = getattr(connector, "watch", None)
        with nullcontext() if watch is None else watch(
            self.spec.name, self._member
        ) as read:
            self._read_watch = read
            try:
                yield
            finally:
                self._merge_watch()
                self._read_watch = None

    def covers(self, spec: HarnessLaunchSpec) -> bool:
        """Whether ``spec`` is still the terminal member this proof is about."""

        return (
            not spec.headless
            and spec.harness == self.spec.harness
            and (spec.member or spec.name) == self._member
        )

    def _merge_watch(self) -> None:
        if self._read_watch is None:
            return
        watch = self._read_watch()
        self._launching = watch.launching
        self._launch_failed = watch.failed
        for pid, birth in watch.programs:
            self._track(pid, birth, True)

    def _check_group(self, pid: int, birth: str, seen: str | None) -> None:
        """Check once per move that this program, seen now, leads its group."""

        if (pid, birth) in self._group_checked:
            return
        self._group_checked.add((pid, birth))
        if leads_own_process_group(pid) or _birth(pid) != seen:
            return
        if seen is not None or _exists(pid):
            self._shares_group = True

    def _track(self, pid: int, birth: str | None, sure: bool) -> None:
        if birth is None:
            known = [item for item in self.programs if item[0] == pid]
            if known:
                for item in known if sure else ():
                    self._check_group(*item, None)
                return
            if program_ended(pid, None):
                self._saw_ended = True
            else:
                self._unidentified = True
            return
        self.programs[pid, birth] = self.programs.get((pid, birth), False) or sure
        if sure:
            self._check_group(pid, birth, birth)

    def _read_row(self, row: Any) -> None:
        pid = row.process_pid
        if type(pid) is not int or pid <= 1:
            self._unidentified = True
            return
        birth = _birth(pid)
        if (
            row.evidence is TerminalEvidence.PROGRAM_ENDED
            and birth is not None
            and (pid, birth) not in self.programs
        ):
            try:
                reused = not process_exited_unreaped(pid, birth)
            except OSError:
                reused = False
            if reused:
                self._saw_ended = True
                return
        self._track(pid, birth, row.evidence is TerminalEvidence.LIVE)

    def observe(self) -> tuple[Any, ...] | None:
        """Read hc once and remember every program it names."""

        if self._supervisor is None or not self._keys:
            return None
        try:
            rows = self._supervisor.member_roles_snapshot(self._keys)
        except Exception:
            return None
        for row in rows or ():
            identity = (row.core_id, row.ref, row.launch_id, row.process_pid)
            if identity not in self._seen:
                self._seen.add(identity)
                self._read_row(row)
        return rows

    def open_programs(self) -> tuple[Program, ...]:
        """The known programs that are not proven ended right now."""

        return tuple(sorted(item for item in self.programs if not program_ended(*item)))

    def left(self) -> dict[Program, bool]:
        """What the next attempt must still prove ended."""

        return {item: self.programs[item] for item in self.open_programs()}

    def settled(self) -> bool:
        """Whether every known program ended, with at least one known."""

        self._merge_watch()
        return (
            (bool(self.programs) or self._saw_ended)
            and not self._unidentified
            and not self._shares_group
            and not self._launching
            and not self._launch_failed
            and not self.open_programs()
        )

    def explain(self, programs: Iterable[Program]) -> str:
        """Name open programs and what to do, without blaming another process."""

        sure, unsure = [], []
        for pid, birth in programs:
            ours = self.programs[pid, birth] and _birth(pid) == birth
            (sure if ours else unsure).append(str(pid))
        parts = []
        if sure:
            parts.append(
                "an earlier program of it is still running on this node "
                f"(process {', '.join(sure)}); end it"
            )
        if unsure:
            parts.append(
                "an earlier program of it, or a child of one, may still be running "
                f"on this node (process or process group {', '.join(unsure)}); look "
                "at it first and end it only if it belongs to this agent"
            )
        return ", and ".join(parts)

    def admit(self) -> None:
        """Refuse, with nothing stopped, a member whose end could not be proven."""

        rows = self.observe() or ()
        self._merge_watch()
        name = self.spec.name
        start = start_command(self.spec)
        if self._shares_group:
            raise SourceRefusal(
                f"a program of agent {name!r} does not have a process group of its "
                "own, so its end cannot be proven and the agent cannot be moved from "
                "this machine; starting it again does not change that"
            )
        if self._unidentified:
            raise SourceRefusal(
                f"not every program of agent {name!r} on this node can be "
                "identified, so its end could not be proven; stop the agent, check "
                f"that none of its programs is left, start it again with {start}, "
                "then retry"
            )
        if self._launching or self._launch_failed:
            what = "is being started" if self._launching else "failed to start"
            raise SourceRefusal(
                f"agent {name!r} {what} while its move was checked; wait until it "
                "runs in one terminal, then retry"
            )
        open_now = self.open_programs()
        open_pids = {pid for pid, _ in open_now}
        live = [
            row
            for row in rows
            if row.evidence is TerminalEvidence.LIVE and row.process_pid in open_pids
        ]
        roles = {row.key.role for row in live}
        if "tui" not in roles:
            raise SourceRefusal(
                f"no running terminal of agent {name!r} was found on this "
                f"node; start the agent first with {start}, then retry"
            )
        if not roles.issuperset(self._roles):
            raise SourceRefusal(
                f"only a part of agent {name!r} is running on this node, so the end "
                "of the other part could not be proven; stop the agent with "
                f"`mobe agent stop {quote(name)}`, check that none of its programs "
                f"is left, start it again with {start}, then retry"
            )
        live_pids = {row.process_pid for row in live}
        left = [item for item in open_now if item[0] not in live_pids]
        if left:
            raise SourceRefusal(
                f"agent {name!r} cannot be moved yet: {self.explain(left)}, then retry"
            )

    def _clear(self, row: Any) -> None:
        live = row.evidence is TerminalEvidence.LIVE
        if not live and (
            row.evidence is TerminalEvidence.UNKNOWN
            or any(pid == row.process_pid for pid, _ in self.open_programs())
        ):
            return
        try:
            self._supervisor.stop_member_terminal(
                row, ended_only=row.evidence is TerminalEvidence.PROGRAM_ENDED
            )
        except Exception:
            return

    def wait(self, timeout: float) -> bool:
        """Clear what the stop left and wait, at most ``timeout`` seconds, for the proof."""

        deadline = time.monotonic() + timeout
        while True:
            rows = self.observe()
            for row in rows or ():
                self._clear(row)
            if not rows and self.settled():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(TERMINAL_QUIESCE_POLL_SECONDS)
