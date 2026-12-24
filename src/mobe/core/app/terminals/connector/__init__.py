# Decision record (file header; no inline comments by repository rule):
# - ``watch`` is for a caller that must prove a member's programs ended (agent
#   teleport).  A stop kills and removes a terminal without waiting for its
#   program, and a launch may finish while the stop runs, so only the connector
#   sees every program.  While a watch is open it collects the identities of
#   the processes held at its start and registered later, whether a launch is
#   in flight, and whether one failed.  A failed launch may have left a program
#   that was never registered, so the watcher must read it as unknown.
# - Without an open watch nothing is collected and a launch runs as before.
"""Production member terminal launch, adoption, and daemon observation."""

from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Lock
from uuid import UUID, uuid4

from mobe.core.app.composition.cells.member_rows.rows import live_member_digest
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts, launch_member_name
from mobe.core.app.plugins import selects_operator_skill
from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    DaemonRequestError, hc_core_socket_path, ipc_errors, process_birth_identity,
    process_parent_pid, read_private_file,
)

from ..members import launch_resource_token, member_launch_binding, member_supervisor, shelve_member_launch
from .prepare import prepare_launch
from .process import MemberProcess


def _row(state, spec):
    return next((row for row in state.harnesses if row.harness == spec.harness and row.name == spec.name
                 and row.member == spec.member and not row.headless), None)


def _launch_digest(app, agent, spec, channel):
    member = launch_member_name(agent, spec)
    facts = AppLocalMemberFacts(app).facts_for(agent.agent_id, member)
    policy = None if channel.authority is None else channel.authority.digest
    return live_member_digest(app, agent_id=agent.agent_id, member=member, live_spec=spec,
                              env_ref=facts.env_ref if facts else None, policy_digest=policy)


@dataclass
class LaunchWatch:
    """The programs and launches one member had while it was watched."""

    member: tuple[str, str]
    programs: set[tuple[int, str]] = field(default_factory=set)
    launching: bool = False
    failed: bool = False


def _launch_member(spec):
    return spec.name, spec.member or spec.name


class MemberTerminalConnector:
    def __init__(self, app, *, inbox, drain_member_turns, supervisor_for=member_supervisor, observe=None, actor_host=None):
        self.app = app
        self.actor_host = actor_host
        self.inbox = inbox
        self.drain_member_turns = drain_member_turns
        self.desired = app.desired_state
        self.supervisor_for = supervisor_for
        self.observe = observe
        self._processes = set()
        self._launching = Counter()
        self._watches = []
        self._guard = Lock()
        self._closed = False

    def automatic_restore_allowed(self, spec):
        if spec.headless or spec.harness not in {'claude', 'pi', 'codex'}:
            return True
        try:
            row = _row(self.desired.load(), spec)
        except Exception:
            return False
        return row is not None and row.status == 'running'

    @contextmanager
    def watch(self, name, member):
        """Yield a reader of what this member ran and launched since the watch began."""
        watch = LaunchWatch((name, member))

        def read():
            with self._guard:
                return replace(watch, programs=set(watch.programs), launching=self._launching[watch.member] > 0)

        with self._guard:
            for process in self._processes:
                if _launch_member(process.spec) == watch.member:
                    watch.programs.update(process.identities())
            self._watches.append(watch)
        try:
            yield read
        finally:
            with self._guard:
                self._watches.remove(watch)

    def __call__(self, spec, channel, launch, gateway):
        member = _launch_member(spec)
        with self._guard:
            self._launching[member] += 1
        try:
            return self._launch(spec, channel, launch, gateway)
        except BaseException:
            with self._guard:
                for watch in self._watches:
                    if watch.member == member:
                        watch.failed = True
            raise
        finally:
            with self._guard:
                self._launching[member] -= 1
                if not self._launching[member]:
                    del self._launching[member]

    def _launch(self, spec, channel, launch, gateway):
        if channel is None:
            raise RuntimeError('Member terminal requires a worker channel')
        with self._guard:
            if self._closed:
                raise RuntimeError('Member terminal connector is closed')
        app = self.app
        agent = app.agents.require(spec.name)
        key = MemberTerminalKey(agent.agent_id, spec.member, 'tui')
        state = self.desired.load()
        token = launch_resource_token(state, spec)
        if not token:
            raise RuntimeError('Member launch no longer owns its lifecycle resource')
        row = _row(state, spec)
        supervisor = self.supervisor_for(app)
        if spec.harness == 'codex':
            from .codex import start_codex_member

            return start_codex_member(self, supervisor, key, spec, row, token, channel, launch, gateway, agent)
        snapshot = supervisor.member_snapshot(key)
        if snapshot is None:
            supervisor.ensure_running()
            snapshot = supervisor.member_snapshot(key)
        decision = reconcile_snapshot(key, 'running', snapshot)
        if decision.action == 'defer':
            raise RuntimeError('Cannot verify the current member terminal')
        session_ref = spec.session_ref or (row.session_ref if row else None)
        binding = None if decision.action == 'adopt' else member_launch_binding(app, state, spec, token)
        prepared = None
        observed = None
        if decision.action == 'adopt':
            observed = next(item for item in snapshot if item.ref == decision.observed_ref)
            if not session_ref or not observed.launch_id or not observed.core_id:
                raise RuntimeError('Member terminal has no verified session or generation')
            launch_id = UUID(hex=observed.launch_id)
            directory = app.state_dir / f'{spec.harness}-member-{launch_id.hex}'
            expected = session_ref.encode()
            retained, _ = read_private_file(directory / 'session-ref', max_bytes=len(expected))
            if retained != expected:
                raise RuntimeError('Live member terminal belongs to a different session')
            supervisor.observe_existing_member(observed)
        else:
            if decision.action == 'retain-stopped' and row is not None and row.status == 'running':
                shelve_member_launch(app, row, token)
                raise RuntimeError('Member program ended and requires explicit resume')
            launch_id = uuid4()
            directory = app.state_dir / f'{spec.harness}-member-{launch_id.hex}'
        endpoint = hc_core_socket_path(app.mobe_home).with_name('m-' + launch_id.hex[:20])
        native_ref = session_ref or channel.session_ref
        running_spec = replace(spec, session_ref=native_ref, status='running')
        if observed is None:
            environment = dict(gateway if launch is None else launch.environment.for_exec())
            cwd = Path(spec.cwd or app._agent_session_domains.agent.resolve_workspace_path(spec.name))
            digest = _launch_digest(app, agent, spec, channel)
            context = getattr(launch, 'runtime_context', None)
            prepared = prepare_launch(
                spec, key=key, channel=channel, context=context or channel.runtime_context, environment=environment,
                cwd=cwd, session_ref=native_ref, mode='resume' if session_ref else 'fresh', digest=digest,
                endpoint=endpoint, launch_id=launch_id, directory=directory,
                gateway_launch=launch if getattr(launch, 'model_execution', None) is not None else None,
                operator_skill=selects_operator_skill(agent),
            )
            terminal_environment = {**environment, **prepared.environment}
            if 'MOBE_WORKER_SESSION_REF_FILE' in prepared.environment:
                terminal_environment.pop('MOBE_WORKER_SESSION_REF', None)
            try:
                custody = nullcontext() if context is None else app._agent_runtime_launch_custody(context)
                with custody:
                    terminal = supervisor.ensure_running_and_run_terminal(
                        prepared.argv, agent_id=key.agent_id, member=key.member, role=key.role,
                        spec_digest=digest, launch_id=launch_id, cwd=str(cwd), keep=True,
                        env=terminal_environment,
                    )
            except BaseException:
                records = supervisor.member_snapshot(key)
                if records is not None and not any(r.launch_id == launch_id.hex for r in records):
                    prepared.cleanup()
                raise
            records = supervisor.member_snapshot(key)
            observed = next((r for r in records or () if r.ref == terminal.address and r.launch_id == launch_id.hex), None)
            if observed is None:
                raise RuntimeError('Member launch acknowledgement has no verified terminal generation')
        process = None
        try:
            if observed.evidence is not TerminalEvidence.LIVE:
                raise RuntimeError('Member program did not reach a live terminal')
            process = MemberProcess(self, supervisor, observed, running_spec, token, channel, directory, endpoint)
            process.launch_binding = binding
            return self._register(process)
        except BaseException:
            if process is not None:
                process.detach()
            if prepared is not None:
                supervisor.stop_member_terminal(observed)
                prepared.cleanup()
            raise

    def _register(self, process):
        process.bind_if_confirmed()
        with self._guard:
            if self._closed:
                raise RuntimeError('Member terminal connector is closed')
            self._processes.add(process)
            for watch in self._watches:
                if watch.member == _launch_member(process.spec):
                    watch.programs.update(process.identities())
        return process

    def open_turns(self, agent_id, member, *, paired=False):
        key = MemberTerminalKey(agent_id, member, 'tui')
        supervisor = self.supervisor_for(self.app)
        if paired:
            from ..supervisor.pair import observe_pair

            pair = observe_pair(supervisor, key)
            if pair.action != 'adopt':
                ended = pair.tui or pair.server
                return MemberTurnSet(launch_id=ended.launch_id if ended else None,
                                     complete=pair.action == 'retain-stopped')
            live = pair.tui
        else:
            rows = supervisor.member_snapshot(key)
            decision = reconcile_snapshot(key, 'running', rows)
            if decision.action in ('retain-stopped', 'relaunch'):
                ended = next((r.launch_id for r in rows if r.ref == decision.observed_ref), None)
                return MemberTurnSet(launch_id=ended, complete=True)
            if decision.action != 'adopt':
                return MemberTurnSet()
            live = next(r for r in rows if r.key == key and r.ref == decision.observed_ref)
        with self._guard:
            processes = [p for p in self._processes if p.observed == live]
        if len(processes) == 1:
            process = processes[0]
            turns = process.relay.open_turns()
            if (turns.launch_id == live.launch_id and turns.source_version[0] == self.app.epoch
                    and process._current() == process.binding
                    and process_birth_identity(process.pid) == process.binding.process_identity
                    and process.relay.open_turns() == turns):
                return turns
        return MemberTurnSet(launch_id=live.launch_id)

    def owns_peer(self, pid: int) -> bool:
        with self._guard:
            markers = dict(identity for process in self._processes for identity in process.identities())
        if not markers:
            return False
        visited = set()
        for _ in range(64):
            if pid is None or pid in visited:
                break
            if pid <= 1:
                return False
            if pid in markers:
                birth = process_birth_identity(pid)
                if birth is None:
                    break
                if birth == markers[pid]:
                    return True
            visited.add(pid)
            pid = process_parent_pid(pid)
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, 'Cannot establish operator ancestry')

    def forget(self, process):
        with self._guard:
            self._processes.discard(process)

    def close(self):
        with self._guard:
            self._closed = True
            processes = tuple(self._processes)
        for process in processes:
            process.detach()
