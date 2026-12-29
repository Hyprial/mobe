"""Compose the Codex app-server, its TUI and the daemon-owned carrier for a member.

A failed start removes its folder once none of its programs is left.  When the host
stops answering after the app-server was run, nobody knows that, so the folder stays;
no later start removes it.
"""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path
from shutil import rmtree
from threading import RLock
from time import monotonic, sleep
from uuid import UUID, uuid4

from mobe.core.app.application.messaging.subscription import notify_agent_directory
from mobe.core.app.plugins import codex_plan, load_manifest, materialize_codex_skill_root, selects_operator_skill
from mobe.core.domain.cells import new_run_ledger
from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.edge.api import invoke_member_report
from mobe.core.runtime.harness import MemberCarrierReports
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import (
    DaemonRequestError, WorkerBinding, ipc_errors, process_birth_identity, read_private_file,
    secure_private_directory, write_private_file_atomic,
)

from ..members import member_launch_binding
from ..supervisor import HcNotWantedError
from ..supervisor.pair import launch_pair, observe_pair
from .process import MemberProcess


class _BoundSubmissionPort:
    def __init__(self, relay):
        self._relay = relay

    def _bound(self, *, existing=False):
        self._relay._verify(existing=existing)
        process = self._relay.process
        return process.connector, process.binding

    @contextmanager
    def submission(self, delivery_id, attempt):
        from mobe.core.app.application.actors.communications import DispatchBusy, attempt_window

        _, binding = self._bound()
        try:
            with attempt_window(binding.actor, binding.member, delivery_id, attempt):
                yield
        except DispatchBusy:
            raise ConnectionError("Member attempt in progress") from None

    def reserve(self, delivery_id, message_ids, cursor, *, expected_attempt=0):
        owner, binding = self._bound()
        keys = owner.app._consumer_read_keys(binding.actor)
        with self._permit(binding):
            return owner.inbox.reserve_member_delivery(
                binding.actor, binding.member, binding.launch_id, delivery_id, message_ids,
                batch_cursor=cursor, recipient_keys=keys, expected_attempt=expected_attempt,
            )

    @contextmanager
    def _permit(self, binding):
        from mobe.core.app.application.actors.communications import DispatchBusy, dispatch_window

        process = self._relay.process
        try:
            with dispatch_window(binding.actor, binding.member):
                if not process._can_dispatch() or not process._launch_current():
                    raise ConnectionError("Member no longer accepts new attempts")
                yield
        except DispatchBusy:
            raise ConnectionError("Member admission in progress") from None

    @contextmanager
    def admission(self, delivery_id, attempt):
        owner, binding = self._bound()
        with self._permit(binding):
            row = owner.inbox.member_delivery(binding.actor, binding.member, delivery_id)
            if (not row or row["state"] != "unknown" or row["attempt"] != attempt
                    or row["launchId"] != binding.launch_id):
                raise ConnectionError("Inbox no longer grants this native start")
            yield

    def confirm(self, delivery_id, attempt, turn_id):
        owner, binding = self._bound(existing=True)
        return owner.inbox.confirm_member_delivery(
            binding.actor, binding.member, binding.launch_id, delivery_id, attempt, turn_id,
        )

    def deliveries(self, *, after=0, limit=100):
        owner, binding = self._bound(existing=True)
        return owner.inbox.member_deliveries(binding.actor, binding.member, after=after, limit=limit)

    def _occupancy(self):
        owner, binding = self._bound()
        foreign_ids, foreign_cursors = set(), set()
        after, successor = 0, None
        while True:
            rows = owner.inbox.member_deliveries(binding.actor, after=after, limit=100)
            for row in rows:
                successor = row['batchCursor'] or successor
                if row['member'] != binding.member:
                    foreign_ids.update(row['messageIds'])
                    foreign_cursors.add(row['batchCursor'])
            if len(rows) < 100:
                return foreign_ids, foreign_cursors, successor
            after = rows[-1]['seq']

    def request(self, method, params):
        if method == 'message.pending.list' and not params:
            result = self._relay.worker(method, {})
            if result.get('ok'):
                foreign, _, _ = self._occupancy()
                return {**result, 'messages': [m for m in result['messages'] if m['messageId'] not in foreign]}
            return result
        foreign, cursors, successor = self._occupancy()
        if method in ('message.ack', 'message.settle_hint') and set(params) == {'messageId'}:
            if params['messageId'] not in foreign:
                return self._relay.worker(method, params)
        if method == 'message.pending.batch' and (not params or set(params) == {'cursor'}):
            if params and params['cursor'] in cursors:
                return {'ok': False}
            selection = params or ({'afterCursor': successor} if successor else {})
            result = self._relay.worker(method, selection)
            if result.get('ok'):
                foreign, cursors, _ = self._occupancy()
                if result.get('cursor') in cursors or any(m['messageId'] in foreign for m in result['items']):
                    return {'ok': False}
            return result
        return {'ok': False}


class _DaemonCarrier:
    def __init__(self, process, client):
        self.process = process
        self.client = client
        self._lock = RLock()
        self._revision = 0
        owner = process.connector
        self.reports = MemberCarrierReports(process.binding, owner.app.epoch, new_run_ledger(partial(
            notify_agent_directory, owner.app, process.binding.actor)), inbox=owner.inbox,
                                            drain_member_turns=owner.drain_member_turns, observe=owner.observe)
        self.carrier = None

    def _verify(self, *, existing=False):
        """Admit a carrier request only for the live current launch.

        A launch desired state no longer names, or whose terminal ended or is
        gone, never comes back: answer SESSION_SUPERSEDED so the carrier goes
        quiet. Evidence that may still recover answers STALE_SESSION.
        """
        process = self.process
        if process.matches_current_launch(existing=existing):
            return
        if not process._launch_current():
            raise DaemonRequestError(ipc_errors.SESSION_SUPERSEDED, 'Codex member launch changed')
        if process._observed() in (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.ABSENT):
            raise DaemonRequestError(ipc_errors.SESSION_SUPERSEDED, 'Codex member terminal ended')
        raise DaemonRequestError(ipc_errors.STALE_SESSION, 'Codex member terminal is not live')

    def report(self, method, params):
        with self._lock:
            self._verify()
            result = invoke_member_report(self.reports, method, params)
            self._revision += 1
            return result

    def worker(self, method, params):
        self._verify()
        binding = self.process.binding
        worker = WorkerBinding(binding.actor, binding.session_ref, self.reports.daemon_epoch)
        return self.process.connector.app.dispatch_worker_relay(worker.envelope({
            'version': 1, 'id': uuid4().hex, 'method': method, 'params': params,
        }))

    def open_turns(self):
        with self._lock:
            producer, complete, reports = self.reports.open_turns()
            return MemberTurnSet(self.process.binding.launch_id, (self.reports.daemon_epoch, producer, self._revision),
                                 complete, reports)

    def start(self):
        from mobe.core.app.actor_custody import standalone_actor_host_registry
        from mobe.core.edge.adapters.harness.codex.interface import create_member_carrier

        process = self.process
        port = _BoundSubmissionPort(self)
        actor_host = process.connector.actor_host
        carrier = create_member_carrier(
            self.client, binding=process.binding, report_request=self.report, worker_request=port.request,
            state_path=process.directory / 'carrier.sqlite3', actor_host=actor_host,
            actor_host_fallback=standalone_actor_host_registry if actor_host is None else None,
            logger=process.connector.app._logger.bind(component='codex-carrier'), submission_port=port,
        )
        try:
            carrier.start()
        except BaseException:
            carrier.stop()
            raise
        self.carrier = carrier

    def close(self):
        if self.carrier is None:
            self.client.disconnect()
        else:
            self.carrier.stop(disconnect=self.client.disconnect)


class CodexMemberProcess(MemberProcess):
    def __init__(self, owner, supervisor, pair, spec, token, channel, directory, client):
        self.pair = pair
        self.server_birth = process_birth_identity(pair.server.process_pid) if pair.server.process_pid else None
        if not self.server_birth:
            raise RuntimeError('Cannot verify Codex app-server process identity')
        super().__init__(owner, supervisor, pair.tui, spec, token, channel, directory, client)

    def _make_relay(self, client):
        return _DaemonCarrier(self, client)

    def identities(self):
        return (*super().identities(), (self.pair.server.process_pid, self.server_birth))

    def _read_pair(self):
        pair = observe_pair(self.supervisor, self.observed.key)
        for current, original, birth in ((pair.server, self.pair.server, self.server_birth),
                                         (pair.tui, self.pair.tui, self.binding.process_identity)):
            if current is None:
                continue
            if (current.ref, current.core_id, current.launch_id) != (original.ref, original.core_id, original.launch_id):
                return None, TerminalEvidence.ABSENT
            if current.evidence is TerminalEvidence.LIVE and (current.process_pid != original.process_pid
                    or process_birth_identity(current.process_pid) != birth):
                return None, TerminalEvidence.UNKNOWN
        evidence = {'adopt': TerminalEvidence.LIVE, 'retain-stopped': TerminalEvidence.PROGRAM_ENDED,
                    'defer': TerminalEvidence.UNKNOWN, 'relaunch': TerminalEvidence.HOST_LOST}
        return pair, evidence[pair.action]

    def _observed(self):
        return self._read_pair()[1]

    def _stop_observed(self, *, ended_only=False):
        pair, evidence = self._read_pair()
        if evidence is TerminalEvidence.UNKNOWN:
            raise RuntimeError('Cannot verify Codex terminal pair before stopping')
        if pair and (not ended_only or evidence is TerminalEvidence.PROGRAM_ENDED):
            pair.remove(self.supervisor)


def _thread(client, expected):
    from mobe.core.edge.adapters.harness.codex.interface import (
        THREAD_START_TIMEOUT_SECONDS_DEFAULT, CodexInteractiveResumePending,
    )

    deadline = monotonic() + THREAD_START_TIMEOUT_SECONDS_DEFAULT
    while True:
        try:
            return client.member_thread(expected=expected)
        except CodexInteractiveResumePending:
            if monotonic() >= deadline:
                raise
            sleep(0.05)


def _verify_bound_pair(app, agent, spec, row, channel, pair):
    from . import _launch_digest

    if (row is None or not row.session_ref or row.model_binding is None or spec.model_binding is None
            or row.model_binding['bindingRef'] != spec.model_binding['bindingRef']
            or replace(row, model_binding=spec.model_binding) != spec):
        raise RuntimeError('Codex member configuration differs from the saved launch')
    original = _launch_digest(app, agent, row, channel)
    if pair.tui.spec_digest != original or pair.server.spec_digest != original:
        raise RuntimeError('Codex member binding differs from the live pair')


def start_codex_member(owner, supervisor, key, spec, row, token, channel, launch, gateway, agent):
    from mobe.core.app.application.actors.communications import native_allowed
    from . import _launch_digest
    from mobe.core.edge.adapters.harness.codex.interface import connect_codex_member, prepare_codex_terminals

    from mobe.core.app.application.model_binding.admission import select

    app = owner.app
    pair = observe_pair(supervisor, key)
    if pair.action == 'defer':
        supervisor.ensure_running(wanted=lambda: not app.stop_event.is_set())
        pair = observe_pair(supervisor, key)
    if pair.action == 'defer':
        raise RuntimeError('Cannot verify Codex terminal pair')
    session = spec.session_ref or (row.session_ref if row else None)
    context = getattr(launch, 'runtime_context', None) or channel.runtime_context
    cwd = Path(spec.cwd or app._agent_session_domains.agent.resolve_workspace_path(spec.name))
    adopted = pair.action == 'adopt'
    adopting_bound_pair = adopted and getattr(launch, 'model_execution', None) is not None
    binding = None if adopted else member_launch_binding(app, owner.desired.load(), spec, token)
    generation = UUID(hex=pair.tui.launch_id) if adopted else uuid4()
    if any(not part or Path(part).name != part or part == '..' for part in (key.agent_id, key.member)):
        raise ValueError('Codex member requires a valid agent and member directory name')
    directory = app.state_dir / 'hc' / 'codex' / key.agent_id / key.member / generation.hex
    if directory.resolve() != directory:
        raise ValueError('Codex member directory must lie inside the private state directory')
    client = None
    created = False
    gone = []
    try:
        if adopted:
            if not session:
                raise RuntimeError('Codex member has no confirmed session')
            stored, _ = read_private_file(directory / 'session-ref', max_bytes=len(session.encode()))
            if stored != session.encode():
                raise RuntimeError('Codex member session changed')
            native = context.roots.native_root
            if adopting_bound_pair:
                from mobe.core.runtime.ports.interface import execution_directory
                select(app, spec)
                _verify_bound_pair(app, agent, spec, row, channel, pair)
                native = execution_directory(spec, launch)
            supervisor.observe_existing_member(pair.tui)
            client = connect_codex_member(directory, cwd=cwd, native_root=native)
        else:
            digest = _launch_digest(app, agent, spec, channel)
            pair.remove(supervisor)
            secure_private_directory(directory.parent, create=True)
            directory.mkdir(mode=0o700)
            created = True
            environment = dict(gateway if launch is None else launch.environment.for_exec())
            plan = codex_plan(load_manifest(channel.mobe_home), operator_skill=selects_operator_skill(agent))
            custody = app._agent_runtime_launch_custody(context) if launch is not None else nullcontext()
            with custody:
                prepared = prepare_codex_terminals(
                    spec, context=context, command=spec.command or spec.resolved_command(('codex',)), cwd=cwd,
                    generation_dir=directory, full_access=channel.full_access, environment=environment, session_ref=session,
                    config_args=plan.config_args,
                    extra_skill_roots=(materialize_codex_skill_root(plan.skill_dirs, directory / 'skills'),)
                    if plan.skill_dirs else (),
                    **({'gateway_launch': launch} if getattr(launch, 'model_execution', None) is not None else {}),
                    interactive_channel=dict(actor=channel.actor, mobe_home=channel.mobe_home, state_dir=channel.state_dir,
                                             session_ref_file=directory / 'session-ref'),
                )
                client = prepared.client

                def run(role):
                    argv = prepared.server_argv if role == 'app-server' else prepared.tui_argv
                    try:
                        return supervisor.ensure_running_and_run_terminal(argv, agent_id=key.agent_id, member=key.member,
                            role=role, spec_digest=digest, launch_id=generation, cwd=str(cwd), env=prepared.environment,
                            keep=False, wanted=lambda: not app.stop_event.is_set() and native_allowed(app, spec))
                    except HcNotWantedError:
                        if role == 'app-server':
                            gone.append(role)
                        raise

                pair = launch_pair(supervisor, key, generation, run, client.connect, lambda: gone.append('pair'))
        native = _thread(client, session)
        if not native or (session and native != session):
            raise RuntimeError('Codex member has a different native thread')
        if not adopted:
            write_private_file_atomic(directory / 'session-ref', native.encode(), exclusive=True)
        if observe_pair(supervisor, key) != pair:
            raise RuntimeError('Codex member changed during thread confirmation')
        if adopting_bound_pair:
            select(app, spec)
        process = CodexMemberProcess(owner, supervisor, pair, replace(spec, session_ref=native, status='running'),
                                     token, channel, directory, client)
        process.launch_binding = binding
        try:
            return owner._register(process)
        except BaseException:
            client = None
            process.detach()
            raise
    except BaseException:
        if client is not None:
            client.disconnect()
        if created:
            current = observe_pair(supervisor, key)
            if gone or current.action != 'defer':
                if all(r is None or r.launch_id == generation.hex for r in (current.server, current.tui)):
                    current.remove(supervisor)
                rmtree(directory)
        raise
