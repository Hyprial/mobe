"""A daemon's observation and relay for one identified terminal generation."""

from dataclasses import replace
from functools import partial
from shutil import rmtree
from threading import RLock

from mobe.core.app.application.messaging.subscription import notify_agent_directory
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import ProcessLiveness, ProcessLivenessState, process_birth_identity, read_private_file

from ..carrier import MemberCarrierBinding, MemberCarrierRelay
from ..members import launch_resource_token, shelve_member_launch


class MemberProcess:
    def __init__(self, connector, supervisor, observed, spec, token, channel, directory, endpoint):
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
        self.pid = observed.process_pid
        self.startup_warnings: tuple[str, ...] = ()
        marker = process_birth_identity(self.pid) if self.pid else None
        if not marker:
            raise RuntimeError("Member terminal has no verifiable process identity")
        self.binding = MemberCarrierBinding(channel.actor, observed.key.member, observed.launch_id,
                                            self.session_ref, self.pid, marker)
        self.relay = self._make_relay(endpoint)

    def _make_relay(self, endpoint):
        connector = self.connector
        verifier, _ = read_private_file(self.directory / 'member-report.sha256', max_bytes=32)
        return MemberCarrierRelay(
            endpoint, self.binding, current=self._current, token_digest=verifier,
            in_process=self.spec.harness == "pi",
            daemon_epoch=connector.app.epoch, observe=connector.observe,
            inbox=connector.inbox, drain_member_turns=connector.drain_member_turns,
            directory_notice=partial(notify_agent_directory, connector.app, self.binding.actor),
        )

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
                          (self.spec.harness, self.spec.name, self.spec.member, self.session_ref)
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

    def bind_if_confirmed(self):
        with self._lock:
            if not self._listening and self._current() is not None:
                self.relay.start()
                self._listening = True

    @property
    def dispatch_ready(self):
        return not self._closed and self.relay.reports.ready and self._can_dispatch()

    def read_run_facts(self):
        with self._lock:
            facts = self.relay.reports.snapshot()
            status = None if self._closed else self.supervisor.member_status(self.observed)
            state, kind, since = status or (None, None, None)
            return replace(facts, terminal_observed=True, terminal_status=state,
                           terminal_status_kind=kind, terminal_status_since_ms=since)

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
                elif evidence is TerminalEvidence.PROGRAM_ENDED and not self._settle_end():
                    state = ProcessLivenessState.UNKNOWN
                else:
                    self._release(cleanup=True)
            return ProcessLiveness(state, state is not ProcessLivenessState.UNKNOWN, self.pid,
                                   self.binding.process_identity)

    def _shelve(self):
        return shelve_member_launch(self.connector.app, self.spec, self.token, launch_binding=self.launch_binding)

    def _settle_end(self):
        desired = self.connector.desired
        if self.connector.app.stop_event.is_set():
            return False
        if self._shelve():
            self._stop_observed(ended_only=True)
            return True
        return launch_resource_token(desired.load(), self.spec) != self.token

    @property
    def running(self):
        return self.liveness().state is not ProcessLivenessState.DEAD

    def stop(self):
        with self._lock:
            if self._closed:
                return
            evidence = self._observed()
            if evidence is TerminalEvidence.UNKNOWN:
                raise RuntimeError("Cannot verify member terminal before stop")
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
        self.relay.close()
        self.connector.forget(self)
        if cleanup and self.directory.exists():
            rmtree(self.directory)
