# Decision record (file header; no inline comments by repository rule):
# - The rule: yes only when every program this member is known to have had is
#   proven ended, and at least one is known.  Absence of information is no.  A
#   wrong yes leaves one session with two running agents.
# - A program is known by pid and birth identity.  Identities come from every
#   hc row whatever its evidence, from the connector's watch (the processes the
#   stop really stops, and launches that finish meanwhile), and from programs
#   an earlier refused attempt could not prove ended.
# - An empty list, an unreachable core or a row that disappears clears nothing:
#   holders keep programs running without their core, and a restarted core may
#   list nothing.  A row without a pid stays unidentified and means no.
# - A program has ended when its pid is gone, or was reused, or is an unreaped
#   zombie, and its process group is empty.  hc starts a program as the leader
#   of its own group, so the group id is the pid.  A pid is not reused while a
#   group with that id exists, so a different birth identity also proves the
#   group empty.  A live program that does not lead its group is unidentified.
# - ``*_group_has_live_members`` answers ``None`` for an unreadable table and
#   for an empty group alike; the existence probe runs first to tell the empty
#   group apart, and after it ``None`` means no.  Both readers are asked in
#   turn; the one whose process table this machine lacks has no answer.
# - Known escape: a child that moved itself to another group or session is not
#   seen.  It can outlive a yes.
# - A lost or ended row is removed only after its program is proven ended, so a
#   refused attempt does not destroy the evidence the next attempt needs.
# - ``admit`` refuses before anything is stopped.  It wants a live terminal,
#   because the identity of a program that ended earlier is stored nowhere.
"""Proof that every known program of a terminal member has ended."""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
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

Program = tuple[int, str | None]


def start_command(spec: HarnessLaunchSpec) -> str:
    """The command that resumes this member from its kept launch row."""

    command = f"mobe agent start {spec.harness} --name {quote(spec.name)}"
    if spec.member and spec.member != spec.name:
        command += f" --member {quote(spec.member)}"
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

    try:
        probe_process(pid)
    except ProcessLookupError:
        return _group_ended(pid)
    except OSError:
        return False
    current = _birth(pid)
    if birth is None or current is None:
        return False
    if current != birth:
        return True
    try:
        return process_exited_unreaped(pid, birth) and _group_ended(pid)
    except OSError:
        return False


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
    """What one teleport attempt knows about the programs of one member."""

    def __init__(
        self, app: Any, spec: HarnessLaunchSpec, known: Iterable[Program] = ()
    ) -> None:
        self.spec = spec
        self.programs: set[Program] = set(known)
        self.stopping = False
        self._app = app
        self._member = spec.member or spec.name
        self._unidentified = False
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

    def _merge_watch(self) -> None:
        if self._read_watch is None:
            return
        watch = self._read_watch()
        self._launching = watch.launching
        self._launch_failed = watch.failed
        for pid, birth in watch.programs:
            self._track(pid, birth)

    def _track(self, pid: int, birth: str | None) -> None:
        if (pid, birth) in self.programs:
            return
        self.programs.add((pid, birth))
        if (
            birth is not None
            and not leads_own_process_group(pid)
            and _birth(pid) == birth
        ):
            self._unidentified = True

    def observe(self) -> tuple[Any, ...] | None:
        """Read hc once and remember every program it names."""

        if self._supervisor is None or not self._keys:
            return None
        try:
            rows = self._supervisor.member_roles_snapshot(self._keys)
        except Exception:
            return None
        for row in rows or ():
            pid = row.process_pid
            identity = (row.core_id, row.ref, row.launch_id, pid)
            if identity in self._seen:
                continue
            self._seen.add(identity)
            if type(pid) is not int or pid <= 1:
                self._unidentified = True
            else:
                self._track(pid, _birth(pid))
        return rows

    def open_programs(self) -> tuple[Program, ...]:
        """The known programs that are not proven ended right now."""

        return tuple(
            sorted(
                (item for item in self.programs if not program_ended(*item)),
                key=lambda item: item[0],
            )
        )

    def settled(self) -> bool:
        """Whether every known program ended, with at least one known."""

        self._merge_watch()
        return (
            bool(self.programs)
            and not self._unidentified
            and not self._launching
            and not self._launch_failed
            and not self.open_programs()
        )

    def admit(self) -> None:
        """Refuse, with nothing stopped, a member whose end could not be proven."""

        rows = self.observe()
        self._merge_watch()
        live = {
            row.process_pid
            for row in rows or ()
            if row.evidence is TerminalEvidence.LIVE
        }
        if not any(
            row.evidence is TerminalEvidence.LIVE and row.key.role == "tui"
            for row in rows or ()
        ):
            raise SourceRefusal(
                f"no running terminal of agent {self.spec.name!r} was found on this "
                f"node; start the agent first with {start_command(self.spec)}, "
                "then retry"
            )
        left = [str(pid) for pid, _ in self.open_programs() if pid not in live]
        if left:
            raise SourceRefusal(
                f"an earlier program of agent {self.spec.name!r} may still be running "
                f"on this node (process {', '.join(left)}); end it, then retry"
            )
        if self._unidentified:
            raise SourceRefusal(
                f"not every program of agent {self.spec.name!r} on this node can be "
                "identified, so its end could not be proven; stop the agent, check "
                "that none of its programs is left, start it again with "
                f"{start_command(self.spec)}, then retry"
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
