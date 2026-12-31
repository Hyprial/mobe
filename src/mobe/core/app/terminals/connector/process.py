"""A daemon's observation of one identified terminal generation, by hc's state alone.

Decision record (#2473, 2026-12-25):
- A program at its input box reports a state within seconds, so a running program
  without one is never shown as ready. Codex reports nothing while it asks about
  the folder or its hooks, and Claude nothing at its question about a new MCP
  server. The kind then says why there is no state: ``trust`` when Codex was
  forecast to ask about the folder, ``starting`` for the time a tool server may
  take, ``silent`` after that. The screen of the program is never read.
- The first state ends the forecast for good, also when hc later loses the state.
  The forecast is not kept over a daemon restart: the member is then ``starting``
  or ``silent`` by hc's own start time.
- For Claude the forecast only goes into the start answer, because hc reports its
  folder question itself and a forecast could hide a different question.
"""

import shlex
import time
from dataclasses import replace
from shutil import rmtree
from threading import RLock

from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.runtime.harness import MemberCarrierBinding
from mobe.core.runtime.ports import RunFacts, TerminalEvidence
from mobe.kernel import ProcessLiveness, ProcessLivenessState, process_birth_identity

from ..members import launch_resource_token, shelve_member_launch
from ..supervisor import TerminalStopUnconfirmedError

_AT_WORK = ("working", "blocked")
_STARTING_MS = 130_000


def trust_warnings(spec, expected):
    """What the start answer says when the program will ask about its folder."""
    if not expected:
        return ()
    member = () if spec.member in (None, spec.name) else ("--member", spec.member)
    command = shlex.join(("mobe", "agent", "tui", "attach", spec.name, *member))
    return (f"等你在终端里确认是否信任这个文件夹。请在运行它的电脑上执行 {command}",)


class MemberProcess:
    launch_warnings = ()
    start_notes = ()
    trust_warnings = ()
    trust_expected = False

    def __init__(self, connector, supervisor, observed, spec, token, channel, directory):
        self.connector = connector
        self.supervisor = supervisor
        self.observed = observed
        self.spec = spec
        self.token = token
        self.session_ref = spec.session_ref
        self.worker_channel = replace(channel, session_ref=self.session_ref)
        self.directory = directory
        self._lock = RLock()
        self._closed = False
        self._listening = False
        self._reported = False
        self._ended_removed = False
        self.pid = observed.process_pid
        marker = process_birth_identity(self.pid) if self.pid else None
        if not marker:
            raise RuntimeError("Member terminal has no verifiable process identity")
        self.binding = MemberCarrierBinding(channel.actor, observed.key.member, observed.launch_id,
                                            self.session_ref, self.pid, marker)

    @property
    def startup_warnings(self):
        return (*self.launch_warnings, *self.start_notes, *(() if self._reported else self.trust_warnings))

    @startup_warnings.setter
    def startup_warnings(self, texts):
        """The launcher adds its own texts here; they stay when the others are replaced or no longer true."""
        with self._lock:
            known = (*self.launch_warnings, *self.trust_warnings)
            self.start_notes = tuple(text for text in texts if text not in known)

    def add_start_note(self, text):
        with self._lock:
            self.start_notes = (*self.start_notes, text)

    def identities(self):
        return ((self.pid, self.binding.process_identity),)

    def _stop_observed(self, *, ended_only=False):
        self.supervisor.stop_member_terminal(self.observed, ended_only=ended_only)

    def _observed(self):
        rows = self.supervisor.member_snapshot(self.observed.key)
        if rows is None:
            return TerminalEvidence.UNKNOWN
        for row in rows:
            if (row.ref, row.core_id, row.launch_id) == (
                self.observed.ref, self.observed.core_id, self.observed.launch_id,
            ):
                if row.evidence is TerminalEvidence.LIVE and row.process_pid != self.pid:
                    return TerminalEvidence.UNKNOWN
                if any(other != row and other.evidence is TerminalEvidence.LIVE for other in rows):
                    return (TerminalEvidence.UNKNOWN if row.evidence is TerminalEvidence.LIVE
                            else TerminalEvidence.ABSENT)
                return row.evidence
        return TerminalEvidence.ABSENT

    def _launch_current(self):
        """Whether desired state still names this launch, regardless of terminal evidence."""
        state = self.connector.desired.load()
        current_row = any(row.status == 'running' and not row.headless and
                          (row.harness, row.name, row.member, row.session_ref) ==
                          (self.spec.harness, self.spec.name, self.spec.member, self.spec.session_ref)
                          for row in state.harnesses)
        return not self._closed and current_row and launch_resource_token(state, self.spec) == self.token

    def _observed_binding(self):
        if self._launch_current() and self._observed() is TerminalEvidence.LIVE:
            return self.binding
        return None

    def _can_dispatch(self):
        from mobe.core.app.application.actors.communications import native_allowed

        return self.spec.harness == "external" or native_allowed(self.connector.app, self.spec)

    def _current(self):
        return self._observed_binding() if self._can_dispatch() else None

    def matches_current_launch(self, *, existing):
        """Keep in-flight turns observable without granting a suspended launch new work."""
        if self._current() == self.binding:
            return True
        return existing and not self._can_dispatch() and self._observed_binding() == self.binding

    def _listen(self):
        self.connector.notices.attach(self.binding.actor, self.observed, self.spec.harness, dispatch=self._notice)

    def _notice(self, send):
        """A notice owed by the previous launch cannot wake it after handover begins."""
        from mobe.core.app.application.actors.communications import DispatchBusy, dispatch_window

        try:
            with dispatch_window(self.binding.actor, self.binding.member):
                if self._current() == self.binding:
                    send()
        except DispatchBusy:
            return

    def _unlisten(self):
        self.connector.notices.detach(self.binding.actor, self.observed)

    def bind_if_confirmed(self):
        with self._lock:
            if not self._listening and self._current() is not None:
                self._listen()
                self._listening = True

    @property
    def dispatch_ready(self):
        return not self._closed and self._listening and self._can_dispatch()

    def _without_state(self):
        """Why a running program has no state yet; None when it had one or cannot be observed."""
        started = None if self._closed or self._reported else self.supervisor.member_started_ms(self.observed)
        if started is None:
            return None
        if self.trust_expected:
            return "trust"
        return "starting" if time.time_ns() // 1_000_000 - started <= _STARTING_MS else "silent"

    def read_run_facts(self):
        with self._lock:
            status = None if self._closed else self.supervisor.member_status(self.observed)
            state, kind, since = status or (None, self._without_state(), None)
            self._reported |= state is not None and kind != "trust"
            return RunFacts(
                source_epoch=self.binding.launch_id, known=state is not None, running=not self._closed,
                open_count=int(state in _AT_WORK), since_ms=since, terminal_observed=True, terminal_status=state,
                terminal_status_kind=kind, terminal_status_since_ms=since)

    def open_turns(self):
        """Whether a restart would interrupt work, by hc's state."""
        status = self.supervisor.member_status(self.observed)
        return MemberTurnSet(self.observed.launch_id, complete=status is not None and status[0] not in _AT_WORK)

    def liveness(self):
        with self._lock:
            state = ProcessLivenessState.DEAD
            if not self._closed:
                evidence = self._observed()
                if evidence is TerminalEvidence.LIVE:
                    self.bind_if_confirmed()
                    state = ProcessLivenessState.ALIVE
                elif evidence is TerminalEvidence.UNKNOWN:
                    state = ProcessLivenessState.UNKNOWN
                elif (
                    evidence is TerminalEvidence.PROGRAM_ENDED
                    or (evidence is TerminalEvidence.ABSENT and self._ended_removed)
                ) and not self._settle_end():
                    state = ProcessLivenessState.UNKNOWN
                else:
                    self._release(cleanup=True)
            return ProcessLiveness(state, state is not ProcessLivenessState.UNKNOWN, self.pid,
                                   self.binding.process_identity)

    def _shelve(self):
        return shelve_member_launch(self.connector.app, self.spec, self.token, launch_binding=self.launch_binding)

    def _shelve_ready(self, state):
        key = f"harness:{self.spec.harness}:{self.spec.member or self.spec.name}"
        if not any(
            row == self.spec and row.status == "running" and not row.headless
            for row in state.harnesses
        ):
            return False
        return not any(
            receipt.domain == "harness"
            and receipt.resource_key == key
            and not receipt.completed
            and receipt.provenance.resource_token == self.token
            for receipt in state.lifecycle_receipts
        )

    def _settle_end(self):
        desired = self.connector.desired
        if self.connector.app.stop_event.is_set():
            return False
        state = desired.load()
        if launch_resource_token(state, self.spec) != self.token:
            self._ended_removed = False
            return True
        if not self._ended_removed:
            if not self._shelve_ready(state):
                return False
            try:
                self._stop_observed(ended_only=True)
            except TerminalStopUnconfirmedError:
                return False
            self._ended_removed = True
        try:
            settled = self._shelve() or launch_resource_token(desired.load(), self.spec) != self.token
        except Exception:
            return False
        if settled:
            self._ended_removed = False
        return settled

    @property
    def running(self):
        return self.liveness().state is not ProcessLivenessState.DEAD

    def stop(self):
        with self._lock:
            if self._closed:
                return
            evidence = self._observed()
            if evidence is TerminalEvidence.UNKNOWN:
                raise TerminalStopUnconfirmedError("Cannot verify member terminal before stop")
            if evidence is not TerminalEvidence.ABSENT:
                self._stop_observed(ended_only=evidence is TerminalEvidence.PROGRAM_ENDED)
            self._release(cleanup=True)

    def detach(self):
        with self._lock:
            self._release(cleanup=False)

    def _release(self, *, cleanup):
        if self._closed:
            return
        self._closed = True
        self._unlisten()
        self.connector.forget(self)
        if cleanup and self.directory.exists():
            rmtree(self.directory)
