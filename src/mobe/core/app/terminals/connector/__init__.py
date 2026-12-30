"""Production member terminal launch, adoption, and daemon observation.

A saved conversation that is missing is replaced by a new one, never silently (#2542): the name goes into
``app._new_conversations``, which ``agent.list`` shows as ``restoreStatus: new-session``, and the log names the old
reference. Claude, Pi and agy keep the reference; Codex names its new session itself. A session that the start request
names is never replaced: ``app._promised_sessions`` holds it from the request until its program is live.

One Pi conversation is open in one member at a time (#2827): two programs with one session file lose turns. The check
and the claim happen under one lock; a claim lives in memory only until the program runs, then the live terminal is the
record. A program that still runs after a daemon restart is taken over as it is.
"""

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Lock
from uuid import UUID, uuid4

from mobe.core.app.application.messaging.subscription import notify_agent_directory
from mobe.core.app.composition.cells.member_rows import live_member_digest, member_start_text
from mobe.core.app.composition.cells.reconcile import AppLocalMemberFacts, launch_member_name
from mobe.core.app.plugins import selects_operator_skill
from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.runtime.harness import reconcile_snapshot, withheld_services_text
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import (
    DaemonRequestError, ipc_errors, process_birth_identity,
    process_parent_pid, read_private_file,
)

from .. import HcTransportError
from ..agents import HcAgentTerminals
from ..members import (
    active_launch_operation, has_unread, launch_resource_token, member_launch_binding, member_supervisor,
    message_reader, pi_session_holder, refuse_session_in_use, start_ended_member,
)
from ..notices import AgentNotices
from ..old_codex import NOT_CONFIRMED, end_old_codex
from ..supervisor import HcNotWantedError, terminal_user_folders
from .prepare import SavedSessionUnusable, has_saved_session, prepare_launch
from .process import MemberProcess, trust_warnings


def _row(state, spec):
    return next((row for row in state.harnesses if row.harness == spec.harness and row.name == spec.name
                 and row.member == spec.member and not row.headless), None)


def _launch_digest(app, agent, spec, channel):
    member = launch_member_name(agent, spec)
    facts = AppLocalMemberFacts(app).facts_for(agent.agent_id, member)
    policy = None if channel.authority is None else channel.authority.digest
    return live_member_digest(app, agent_id=agent.agent_id, member=member, live_spec=spec,
                              env_ref=facts.env_ref if facts else None, policy_digest=policy)


class MemberTerminalConnector:
    def __init__(self, app, *, inbox, drain_member_turns, supervisor_for=member_supervisor, observe=None, actor_host=None):
        self.app = app
        self.actor_host = actor_host
        self.inbox = inbox
        self.drain_member_turns = drain_member_turns
        self.desired = app.desired_state
        self.supervisor_for = supervisor_for
        self.observe = observe
        self.notices = AgentNotices(
            lambda: HcAgentTerminals(self.supervisor_for(app)), pending=self._unread,
            unread=lambda address: has_unread(app, self.inbox, address, taken=False),
            start=partial(start_ended_member, app), changed=partial(notify_agent_directory, app),
            refused=self._notice_refused)
        self._processes = set()
        self._fresh = set()
        self._guard = Lock()
        self._claims = {}
        self._claiming = Lock()
        self._closed = False

    def message_arrived(self, address):
        if not self._closed and address.startswith('agent:'):
            self.notices.arrived(message_reader(self.app, address))

    def _notice_refused(self, address, text):
        self.app._log('warn', 'daemon', 'member.terminal.notice_refused', actor=address, error=text[:300])

    def _unread(self, address):
        """Before a restore is done the entry may not be known; ``announce_unread`` follows it."""
        restored = getattr(self.app, '_restore_done', None)
        return (restored is None or restored.is_set()) and has_unread(self.app, self.inbox, address)

    def automatic_restore_allowed(self, spec):
        from mobe.core.app.application.actors.communications import allowed, native_allowed

        if self.app.agents.find_destroy_plan(self.app._agent_address(spec.name, spec.pinned_owner)) is not None:
            return False
        if spec.harness != 'external' and not native_allowed(self.app, spec):
            return False
        if spec.headless or spec.harness not in {'claude', 'pi', 'codex', 'agy', 'external'}:
            return True
        try:
            row = _row(self.desired.load(), spec)
        except Exception:
            return False
        if row is None or row.status != 'running':
            return False
        if row.harness == 'external':
            return allowed(self.app, self.app.agents.get(spec.name), row)
        from mobe.core.app.application.model_binding.waiting import waits_for_model

        return not waits_for_model(self.app, spec)

    def __call__(self, spec, channel, launch, gateway):
        with ExitStack() as held:
            process = self._start(spec, channel, launch, gateway, held)
        self.note_withheld(process, getattr(launch, 'withheld_services', ()))
        return process

    @contextmanager
    def _claim_session(self, supervisor, agent_id, spec, session_ref):
        claim, own = (agent_id, session_ref), spec.member or spec.name
        with self._claiming:
            with self._guard:
                running = [process.spec for process in self._processes]
            holder = self._claims.get(claim) or pi_session_holder(
                self.app, spec, session_ref, supervisor=supervisor, running=running)
            if holder is not None:
                refuse_session_in_use(self.app, spec, session_ref, holder)
            self._claims[claim] = own
        try:
            yield
            self.app.__dict__.setdefault('_refused_for_session', {}).pop((agent_id, own), None)
        finally:
            with self._claiming:
                del self._claims[claim]

    def _start(self, spec, channel, launch, gateway, held):
        from mobe.core.app.application.actors.communications import native_allowed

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
        if not end_old_codex(app, key.agent_id, key.member, spec.harness):
            raise RuntimeError(NOT_CONFIRMED)
        if spec.harness == 'external':
            from .external.member import start_member

            if launch is not None or gateway:
                raise PermissionError('Communication cannot inherit a worker environment')
            return start_member(self, supervisor, key, spec, row, token, channel, agent,
                                _launch_digest(app, agent, spec, channel))
        if not native_allowed(app, spec):
            raise PermissionError('Native member is reserved for handover')
        if spec.harness == 'codex':
            from .codex import start_codex_member

            return start_codex_member(self, supervisor, key, spec, row, token, channel, launch, gateway, agent)
        snapshot = supervisor.member_snapshot(key)
        if snapshot is None:
            supervisor.ensure_running(wanted=lambda: not app.stop_event.is_set())
            snapshot = supervisor.member_snapshot(key)
        decision = reconcile_snapshot(key, 'running', snapshot)
        if decision.action == 'defer':
            raise RuntimeError('Cannot verify the current member terminal')
        operation_id = active_launch_operation(state, spec, token)
        fresh_entry = None if operation_id is None else getattr(app, '_fresh_start_sessions', {}).get(operation_id)
        fresh_replaced = None
        if (
            decision.action != 'adopt'
            and spec.session_ref is None
            and fresh_entry is not None
            and fresh_entry[:4] == (spec.harness, spec.name, spec.member or spec.name, agent.entity_token)
            and (row is None or row.session_ref in (None, fresh_entry[4]))
        ):
            fresh_replaced = fresh_entry[4]
        fresh_start = fresh_replaced is not None
        if (
            not fresh_start
            and decision.action != 'adopt'
            and operation_id is not None
            and spec.harness == 'pi'
            and spec.session_ref is None
            and row is not None
            and row.session_ref is not None
        ):
            raise DaemonRequestError(
                ipc_errors.HARNESS_START_FAILED,
                'Cannot confirm whether this Pi start replaces the existing conversation; nothing was started.',
            )
        session_ref = None if fresh_start else (spec.session_ref or (row.session_ref if row else None))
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
            launch_id = uuid4()
            directory = app.state_dir / f'{spec.harness}-member-{launch_id.hex}'
        native_ref = session_ref or channel.session_ref
        running_spec = replace(spec, session_ref=native_ref, status='running')
        if observed is None:
            if spec.harness == 'pi':
                held.enter_context(self._claim_session(supervisor, agent.agent_id, spec, native_ref))
            environment = dict(gateway if launch is None else launch.environment.for_exec())
            cwd = Path(spec.cwd or app._agent_session_domains.agent.resolve_workspace_path(spec.name))
            digest = _launch_digest(app, agent, spec, channel)
            context = getattr(launch, 'runtime_context', None)
            model_launch = launch if getattr(launch, 'model_execution', None) is not None else None
            continues = session_ref is not None and (spec.harness == 'agy' or has_saved_session(
                app, spec, session_ref, context=context or channel.runtime_context, environment=environment, cwd=cwd))
            prepared = prepare_launch(
                spec, key=key, channel=channel, context=context or channel.runtime_context, environment=environment,
                cwd=cwd, session_ref=native_ref, mode='resume' if continues else 'fresh', digest=digest,
                launch_id=launch_id, directory=directory,
                gateway_launch=model_launch,
                operator_skill=selects_operator_skill(agent),
                start_text=member_start_text(app, agent, launch_member_name(agent, spec)), log=app._log,
            )
            terminal_environment = {**environment, **prepared.environment}
            terminal_environment.update(terminal_user_folders(terminal_environment, app.mobe_home))
            if 'MOBE_WORKER_SESSION_REF_FILE' in prepared.environment:
                terminal_environment.pop('MOBE_WORKER_SESSION_REF', None)
            try:
                self.require_promised(spec, session_ref, continues and getattr(prepared, 'continues', True))
                custody = nullcontext() if context is None else app._agent_runtime_launch_custody(context)
                with custody:
                    terminal = supervisor.ensure_running_and_run_terminal(
                        prepared.argv, agent_id=key.agent_id, member=key.member, role=key.role,
                        spec_digest=digest, launch_id=launch_id, cwd=str(prepared.cwd), keep=False,
                        env=terminal_environment, wanted=lambda: not app.stop_event.is_set() and native_allowed(app, spec),
                    )
            except HcNotWantedError:
                prepared.cleanup()
                raise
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
            process = MemberProcess(self, supervisor, observed, running_spec, token, channel, directory)
            process.launch_binding = binding
            process.launch_warnings = tuple(getattr(prepared, 'startup_warnings', ()))
            process.trust_warnings = trust_warnings(spec, getattr(prepared, 'trust_question_expected', None))
            if prepared is not None:
                self.note_conversation(
                    spec,
                    fresh_replaced if fresh_start else session_ref,
                    continues and getattr(prepared, 'continues', True),
                    fresh_operation_id=operation_id if fresh_start else None,
                )
            self._register(process, decision.action != 'adopt')
        except BaseException:
            if process is not None:
                process.detach()
            if prepared is not None:
                supervisor.stop_member_terminal(observed)
                prepared.cleanup()
            raise
        self._remove_dead(supervisor, snapshot)
        return process

    def _remove_dead(self, supervisor, records):
        """Forget the earlier launches of a member that runs again; one that stays does no harm."""
        for record in records or ():
            if record.launch_id and record.evidence in (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST):
                try:
                    supervisor.stop_member_terminal(record, ended_only=True)
                except (OSError, RuntimeError, HcTransportError) as error:
                    self.app._log('warn', 'daemon', 'member.terminal.cleanup_deferred', member=record.key.member,
                                  errorType=type(error).__name__)

    def require_promised(self, spec, session_ref, continues):
        """A session that the running start request names is continued or refused, never replaced."""
        promised = getattr(self.app, '_promised_sessions', {}).get((spec.name, spec.member or spec.name))
        if promised is not None and promised == session_ref and not continues:
            raise SavedSessionUnusable(
                f'The conversation {session_ref} is no longer there, and no new one was started.')

    def note_conversation(self, spec, session_ref, continued, *, fresh_operation_id=None):
        """Remember whether this start had to leave the saved conversation behind."""
        member_key = (spec.name, spec.member or spec.name)
        getattr(self.app, '_promised_sessions', {}).pop(member_key, None)
        if fresh_operation_id is not None:
            getattr(self.app, '_fresh_start_sessions', {}).pop(fresh_operation_id, None)
        names = self.app.__dict__.setdefault('_new_conversations', set())
        if session_ref is None or continued:
            names.discard(spec.name)
            return
        names.add(spec.name)
        self.app._log('warn', 'daemon', 'member.terminal.new_conversation', member=spec.member or spec.name,
                      harness=spec.harness, previousSessionRef=session_ref)

    def note_withheld(self, process, services):
        """Say in the start warnings and the log which stored service keys this Agent did not get."""
        if services:
            spec = process.spec
            process.add_start_note(withheld_services_text(services))
            self.app._log('info', 'daemon', 'member.terminal.keys_not_given', member=spec.member or spec.name,
                          harness=spec.harness, services=list(services))

    def _register(self, process, fresh=False):
        if fresh:
            self._fresh.add(process.binding.actor)
        else:
            self._fresh.discard(process.binding.actor)
        process.bind_if_confirmed()
        with self._guard:
            if self._closed:
                raise RuntimeError('Member terminal connector is closed')
            self._processes.add(process)
        return process

    def open_turns(self, agent_id, member):
        key = MemberTerminalKey(agent_id, member, 'tui')
        supervisor = self.supervisor_for(self.app)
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
            if process.spec.harness == "external":
                return MemberTurnSet(launch_id=live.launch_id, complete=True)
            turns = process.open_turns()
            if (turns.launch_id == live.launch_id
                    and (turns.source_version is None or turns.source_version[0] == self.app.epoch)
                    and process.matches_current_launch(existing=True)
                    and process_birth_identity(process.pid) == process.binding.process_identity
                    and process.open_turns() == turns):
                return turns
        return MemberTurnSet(launch_id=live.launch_id)

    def communication(self, actor):
        with self._guard:
            matches = [p for p in self._processes if p.spec.harness == 'external'
                       and p.worker_channel.actor == actor]
        return matches[0] if len(matches) == 1 else None

    def stop_observed(self, observed):
        """End one identified program; when that fails it is watched as before."""
        with self._guard:
            process = next((p for p in self._processes if p.observed.launch_id == observed.launch_id), None)
        if process is None:
            self.supervisor_for(self.app).stop_member_terminal(observed)
        else:
            process.stop()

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
