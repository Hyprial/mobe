"""Production Claude connector lifecycle through the HarnessLauncher dispatch table."""
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import json
import os
import time
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.inbox.authority.full_writer.support import authority as authority


class Supervisor:
    def __init__(self):
        self.rows = ()
        self.launches = []
        self.removed = []
        self.status = {}

    def member_status(self, observed):
        return self.status.get(observed.launch_id)

    def observe_existing_member(self, observed):
        assert observed in self.rows

    def ensure_running(self, *, wanted=lambda: True):
        return self

    def member_snapshot(self, key):
        return self.member_roles_snapshot((key,))

    def member_roles_snapshot(self, keys):
        if self.rows is None:
            return None
        return tuple(row for row in self.rows if row.key in keys)

    def ensure_running_and_run_terminal(self, argv, **kwargs):
        self.launches.append((argv, kwargs))
        key = MemberTerminalKey(kwargs['agent_id'], kwargs['member'], kwargs['role'])
        row = ObservedTerminal(key, str(len(self.launches)), TerminalEvidence.LIVE,
                               kwargs['spec_digest'], 'core', kwargs['launch_id'].hex, process_pid=os.getpid())
        self.rows = (*self.rows, row)
        return SimpleNamespace(address=row.ref)

    def core_absent(self):
        return False

    def stop_member_terminal(self, row, *, ended_only=False):
        current = next(r for r in self.rows if r.ref == row.ref and r.launch_id == row.launch_id)
        if ended_only:
            assert current.evidence is not TerminalEvidence.LIVE
        self.removed.append(current)
        self.rows = tuple(r for r in self.rows if r != current)


@pytest.fixture
def rig(tmp_path_factory, authority):
    from mobe.core.app.terminals.connector import MemberTerminalConnector

    tmp_path = tmp_path_factory.mktemp('hc')
    desired = DesiredStateStore(tmp_path / 'state' / 'desired.json')
    app = SimpleNamespace(
        agents=SimpleNamespace(require=lambda _: SimpleNamespace(agent_id='durable-id', is_main=False),
                               find_destroy_plan=lambda _: None),
        _agent_address=lambda name, owner=None: name,
        desired_state=desired, state_dir=tmp_path / 'state', mobe_home=tmp_path, epoch='epoch',
        stop_event=Event(), _member_terminal_bindings={}, _agent_liveness=SimpleNamespace(binding=lambda _: None),
        _canonical_harness_uri=lambda name, spec: 'agent:owner:node:worker',
        _agent_session_domains=SimpleNamespace(agent=SimpleNamespace(resolve_workspace_path=lambda _: tmp_path)),
    )
    supervisor = Supervisor()
    spec = HarnessLaunchSpec('claude', 'worker', False, member='editor', cwd=str(tmp_path),
                             command=(str(tmp_path / 'claude'),))
    desired.upsert_harness(spec)
    connectors = []

    def boot(harness='claude', context=None):
        connector = MemberTerminalConnector(app, inbox=authority[0], drain_member_turns=lambda: None,
                                         supervisor_for=lambda _: supervisor)
        connectors.append(connector)
        def channel(spec):
            return build_worker_channel(actor='agent:owner:node:worker', session_ref=spec.session_ref or str(uuid4()),
                                        mobe_home=tmp_path, state_dir=app.state_dir, runtime_context=context)
        return connector, HarnessLauncher(interactive_connectors={harness: connector}, worker_channel_factory=channel, actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions)

    yield SimpleNamespace(boot=boot, spec=spec, desired=desired, host=supervisor)
    for connector in connectors:
        connector.close()


@pytest.mark.parametrize('member', ['worker', 'editor'])
def test_first_handover_fences_only_default_member_until_stop_even_after_reboot(rig, member):
    from mobe.core.app.application.actors.communications import Intent, Selections, Subject, worker_online
    from mobe.core.app.terminals.members import restore_member
    from mobe.core.runtime.harness.external import HostRoute
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
    from tests.daemon.lifecycle.lifecycle.ports.support import _request

    connector, launcher = rig.boot()
    app = connector.app
    agent = SimpleNamespace(agent_id='durable-id', is_main=False, actor='worker', entity_token='born',
                            uri='agent:owner:node:worker')
    app.agents.get = app.agents.require = lambda _: agent
    rig.desired.remove_harness('claude', 'worker', 'editor')
    request = _request('fresh', 0, EnsureHarnessCommand('member-start', HarnessLaunchProjection(
        'claude', 'worker', False, member=member, cwd=rig.spec.cwd, command=rig.spec.command)))
    provenance, _ = rig.desired.apply_harness_lifecycle(request)
    process = launcher.start(replace(rig.spec, member=member))
    durable = replace(rig.spec, member=member, session_ref=process.session_ref)
    assert rig.desired.confirm_harness_lifecycle(request.attempt_token, provenance.resource_token, durable)
    process.relay.reports.ready = True
    assert process.running and process.dispatch_ready and process._current() == process.binding
    assert connector.automatic_restore_allowed(durable)
    subject = Subject('issuer', 'uid', 'owner', 'node', agent.uri, 'born', 'worker')
    route = HostRoute('installation', 'member', 'route', 'grant-1')
    proposed = subject.assignment(route, 'version', bytes(32))
    choice = Selections(app.state_dir).begin(Intent(subject, 'switch', None, 'original', proposed), retire=True)
    assert choice.phase == 'stopping'
    assert process.running and not rig.host.removed
    state = {'id': f'claude:{member}', 'running': True, 'name': 'worker'}
    assert worker_online(app, state) == (member == 'editor')
    assert not worker_online(app, {**state, 'id': 'claude:unlisted'})
    assert not worker_online(app, {**state, 'id': 'pi:editor'})
    assert not worker_online(app, {**state, 'id': 'claude:editor'}, specs_by_status_id={})
    assert process.dispatch_ready == (member == 'editor')
    assert process._current() == (process.binding if member == 'editor' else None)
    assert connector.open_turns(agent.agent_id, member).launch_id == process.observed.launch_id
    connector.close()
    after, restarted = rig.boot()
    assert after.automatic_restore_allowed(durable) == (member == 'editor')
    if member == 'worker':
        assert not restore_member(app, rig.desired.load(), durable)
        with pytest.raises(PermissionError):
            restarted.start(durable)
    else:
        assert restarted.start(durable).running
    assert not rig.host.removed and len(rig.host.launches) == 1


def test_fresh_adopt_then_fenced_exit(rig):
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
    from tests.daemon.lifecycle.lifecycle.ports.support import _request

    rig.desired.remove_harness('claude', 'worker', 'editor')
    request = _request('fresh', 0, EnsureHarnessCommand('member-start', HarnessLaunchProjection(
        'claude', 'worker', False, member='editor', cwd=rig.spec.cwd, command=rig.spec.command)))
    provenance, _ = rig.desired.apply_harness_lifecycle(request)
    connector, launcher = rig.boot()
    process = launcher.start(rig.spec)
    argv, kwargs = rig.host.launches[0]
    assert kwargs['agent_id'] == 'durable-id' and kwargs['member'] == 'editor' and kwargs['keep'] is False
    assert argv[argv.index('--session-id') + 1] == process.session_ref
    assert kwargs['env']['MOBE_WORKER_ACTOR'] == 'agent:owner:node:worker'
    cfg = Path(argv[argv.index('--mcp-config') + 1])
    args = json.loads(cfg.read_bytes())['mcpServers']['mobe']['args']
    relay = Path(args[args.index('--member-relay') + 1])
    assert not relay.exists() and process._current() is None
    durable = replace(rig.spec, session_ref=process.session_ref)
    assert rig.desired.confirm_harness_lifecycle(request.attempt_token, provenance.resource_token, durable)
    assert process.running and relay.exists() and process._current() == process.binding
    facts = process.read_run_facts()
    assert facts.known is False and facts.terminal_observed and facts.terminal_status is None
    rig.host.status[process.observed.launch_id] = ('blocked', 'auth', 74)
    facts = process.read_run_facts()
    assert (facts.terminal_status, facts.terminal_status_kind, facts.terminal_status_since_ms) == ('blocked', 'auth', 74)
    connector.close()
    assert process.read_run_facts().terminal_status is None
    assert cfg.exists() and not relay.exists() and not rig.host.removed
    next_connector, restarted = rig.boot()
    adopted = restarted.start(durable)
    assert len(rig.host.launches) == 1 and relay.exists() and adopted.session_ref == process.session_ref
    rig.host.rows = (replace(rig.host.rows[0], evidence=TerminalEvidence.PROGRAM_ENDED),)
    assert not adopted.running
    assert not cfg.exists() and not relay.exists()
    assert rig.desired.load().harnesses == (replace(durable, status='stopped'),)
    assert not next_connector.automatic_restore_allowed(durable)
    assert [r.evidence for r in rig.host.removed] == [TerminalEvidence.PROGRAM_ENDED]


@pytest.mark.parametrize('retained', [None, '6f1c9b3e-52a4-4d0e-9d5c-0b7f6d2a8e11'], ids=['fresh', 'resume'])
def test_claude_member_environment_passes_the_cli_session_check(rig, monkeypatch, retained):
    from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment
    from mobe.kernel.impl.contracts.execution.worker_session import read_worker_session_claim

    connector, _ = rig.boot()
    minted = []

    def channel(spec):
        minted.append(build_worker_channel(
            actor='agent:owner:node:worker', session_ref=spec.session_ref or str(uuid4()),
            mobe_home=connector.app.mobe_home, state_dir=connector.app.state_dir))
        return minted[-1]

    def complete(_spec, worker):
        return ChildEnvironmentLaunch(environment=build_complete_child_environment(
            base={'PATH': '/usr/bin:/bin'}, generated=worker.identity_environment(), secrets=(),
        ), actor=worker.actor, grants=())

    launcher = HarnessLauncher(
        interactive_connectors={'claude': connector}, worker_channel_factory=channel,
        child_environment_factory=complete, actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions)
    spec = replace(rig.spec, session_ref=retained)
    rig.desired.upsert_harness(spec)
    process = launcher.start(spec)
    argv, launch = rig.host.launches[0]
    assert ('--resume' if retained else '--session-id') in argv
    assert minted[0].identity_environment()['MOBE_WORKER_SESSION_REF'] == process.session_ref
    for name in [name for name in os.environ if name.startswith('MOBE_')]:
        monkeypatch.delenv(name)
    for name, value in launch['env'].items():
        monkeypatch.setenv(name, value)
    claim = read_worker_session_claim(lambda actor, ref: (actor, ref), RuntimeError)
    assert claim == ('agent:owner:node:worker', process.session_ref)


@pytest.mark.parametrize('retained', [None, '6f1c9b3e-52a4-4d0e-9d5c-0b7f6d2a8e11'], ids=['fresh', 'resume'])
@pytest.mark.parametrize('own, given', [(None, '120000'), ('', '120000'), ('45000', '45000'), ('300000', '300000'),
                                        ('0', '0'), ('soon', 'soon')])
def test_claude_member_waits_longer_for_tool_servers_unless_the_user_chose(rig, monkeypatch, own, given, retained):
    """MCP_TIMEOUT, in milliseconds, is how long Claude Code lets a tool server start; its default is 30 seconds."""
    monkeypatch.delenv('MCP_TIMEOUT', raising=False)
    if own is not None:
        monkeypatch.setenv('MCP_TIMEOUT', own)
    spec = replace(rig.spec, session_ref=retained)
    rig.desired.upsert_harness(spec)
    rig.boot()[1].start(spec)
    assert rig.host.launches[0][1]['env']['MCP_TIMEOUT'] == given


@pytest.mark.parametrize('case', ['standard', 'users-own', 'agent-own'])
def test_member_terminal_gets_user_folders_instead_of_those_of_the_core(rig, monkeypatch, tmp_path, case):
    from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment

    names = {'XDG_CONFIG_HOME': '.config', 'XDG_DATA_HOME': '.local/share', 'XDG_STATE_HOME': '.local/state'}
    monkeypatch.setattr('mobe.core.app.terminals.supervisor.environment.native_profile_environment',
                        lambda home, source: ({}, ()))
    user = tmp_path / 'user'
    monkeypatch.setenv('HOME', str(user))
    expected = {name: str(user / folder) for name, folder in names.items()}
    for name in names:
        monkeypatch.delenv(name, raising=False)
    base = {'PATH': '/usr/bin:/bin', 'HOME': str(user)}
    if case != 'standard':
        expected = {name: str(tmp_path / case / name) for name in names}
    if case == 'users-own':
        for name, value in expected.items():
            monkeypatch.setenv(name, value)
    if case == 'agent-own':
        base.update(expected, HOME=str(tmp_path / case))

    def complete(_spec, worker):
        return ChildEnvironmentLaunch(environment=build_complete_child_environment(
            base=base, generated=worker.identity_environment(), secrets=(),
        ), actor=worker.actor, grants=())

    connector, _ = rig.boot()
    launcher = HarnessLauncher(
        interactive_connectors={'claude': connector}, child_environment_factory=complete,
        worker_channel_factory=lambda spec: build_worker_channel(
            actor='agent:owner:node:worker', session_ref=spec.session_ref or str(uuid4()),
            mobe_home=connector.app.mobe_home, state_dir=connector.app.state_dir),
        actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions)
    launcher.start(rig.spec)
    environment = rig.host.launches[0][1]['env']
    assert {name: environment.get(name) for name in names} == expected
    assert environment['HOME'] == base['HOME']


def _pi_launch_inputs(rig, tmp_path):
    import subprocess

    home, workspace, native, sessions, projection, sdk = (
        tmp_path / name for name in ('home', 'workspace', 'native', 'sessions', 'projection', 'sdk')
    )
    for path in (home, workspace, native, sessions, projection, sdk):
        path.mkdir(mode=0o700)
    subprocess.run(['git', 'init', '-q', str(workspace)], check=True)
    (sdk / 'package.json').write_text('{"name":"@earendil-works/pi-coding-agent"}')
    binary = sdk / 'pi'
    binary.touch()
    context = SimpleNamespace(harness='pi', roots=SimpleNamespace(
        workspace_root=workspace, native_root=native, projection_root=projection,
        session_root=sessions, agent_home=home,
    ), environment=lambda: {'HOME': str(home), 'PI_CODING_AGENT_DIR': str(native)})
    spec = replace(rig.spec, harness='pi', cwd=str(workspace), command=(str(binary),),
                   args=('--approve', '--offline'))
    return spec, context


def test_pi_member_launch_reports_over_private_ipc_and_survives_adoption(rig, tmp_path):
    from mobe.core.edge.api.mcp.unix import UnixDaemonConnection
    from tests.daemon.harnesses.interactive.member_channel.test_reports import CAPS, END, HELLO, START

    spec, context = _pi_launch_inputs(rig, tmp_path)
    spec = replace(spec, session_ref='pi-session-' + uuid4().hex * 2)
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot('pi', context)
    process = launcher.start(spec)
    argv, launch = rig.host.launches[0]
    assert argv[2] == 'run-tui' and json.loads(argv[-1])['requireExistingSession']
    config_file = Path(launch['env']['MOBE_PI_MEMBER_CONFIG'])
    config = json.loads(config_file.read_bytes())
    assert config['reportToken'] not in repr((argv, launch))
    assert launch['env']['MOBE_WORKER_SESSION_REF'] == spec.session_ref
    assert launch['env']['PI_CODING_AGENT_DIR'] == str(context.roots.native_root)
    identity = {k: config[k] for k in ('reportToken', 'member')}
    identity.update(actor=process.worker_channel.actor, sessionRef=spec.session_ref, producerEpoch='pi-one')
    hello = {k: config[k] for k in ('channelBuildVersion', 'channelProtocolVersion')}
    hello['capabilities'] = CAPS
    request = UnixDaemonConnection(Path(config['relay']))._request_sync
    epoch = {'daemonEpoch': request(HELLO, dict(identity, **hello), None)['daemonEpoch']}
    assert request(START, dict(identity, **epoch, reportId='one'), None)['ok']
    connector.close()
    assert config_file.exists()
    replacement, launcher = rig.boot('pi', context)
    adopted = launcher.start(spec)
    assert adopted.binding == process.binding and len(rig.host.launches) == 1
    request(HELLO, dict(identity, **hello), None)
    assert request(END, dict(identity, **epoch, reportIds=['one']), None)['turnCount'] == 1
    rig.host.rows = (replace(adopted.observed, evidence=TerminalEvidence.PROGRAM_ENDED),)
    assert not adopted.running and not replacement.automatic_restore_allowed(spec)
    assert not config_file.exists()


def test_completion_scope_follows_adopted_launch_and_changes_on_relaunch(rig):
    from mobe import __version__
    from mobe.kernel import CHANNEL_PROTOCOL_VERSION

    def finish(process, *reports):
        binding = process.binding
        params = dict(actor=binding.actor, member=binding.member, sessionRef=binding.session_ref,
                      producerEpoch='reporter')
        carrier = process.relay.reports
        hello = carrier.hello(dict(params, channelBuildVersion=__version__,
                                   channelProtocolVersion=CHANNEL_PROTOCOL_VERSION))
        assert hello['ready']
        return carrier.turn_ended(dict(params, daemonEpoch=hello['daemonEpoch'], reportIds=list(reports)))

    spec = replace(rig.spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot()
    first = launcher.start(spec)
    original = finish(first, 'one', 'two')
    assert original['turnCount'] == 2
    connector.close()

    _, resumed = rig.boot()
    adopted = resumed.start(spec)
    assert adopted.binding.launch_id == first.binding.launch_id
    assert finish(adopted, 'one') == original

    live, = rig.host.rows
    rig.host.rows = (replace(live, evidence=TerminalEvidence.HOST_LOST),)
    assert not adopted.running
    replacement = resumed.start(spec)
    assert replacement.session_ref == first.session_ref
    assert replacement.binding.launch_id != first.binding.launch_id
    assert finish(replacement, 'one')['turnCount'] == 1


def test_resume_host_loss_and_stale_exit(rig):
    spec = replace(rig.spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot()
    process = launcher.start(spec)
    argv, _ = rig.host.launches[0]
    assert argv[argv.index('--resume') + 1] == spec.session_ref
    live = rig.host.rows[0]
    rig.host.rows = None
    assert process.running and process.liveness().state == 'unknown'
    rig.host.rows = (replace(live, evidence=TerminalEvidence.HOST_LOST),)
    assert not process.running and connector.automatic_restore_allowed(spec)
    connector.app.agents.find_destroy_plan = lambda key: object() if key == spec.name else None
    assert not connector.automatic_restore_allowed(spec)
    connector.app.agents.find_destroy_plan = lambda _: None
    replacement = launcher.start(spec)
    second = rig.host.rows[-1]
    rig.desired.remove_harness('claude', 'worker', 'editor')
    rig.desired.upsert_harness(spec)
    rig.host.rows = (replace(second, evidence=TerminalEvidence.PROGRAM_ENDED),)
    assert not replacement.running
    assert rig.desired.load().harnesses == (spec,)


def test_own_member_digest_uses_cell_name_env_and_launched_policy(rig, monkeypatch):
    import mobe.core.app.terminals.connector as module
    from mobe.core.app.composition.cells.member_rows.rows import live_member_digest
    from mobe.core.runtime.harness.worker_channel import WorkerAuthorityPolicy

    connector, _ = rig.boot()
    agent = SimpleNamespace(agent_id='durable-id', actor='worker', uri='agent:owner:node:worker', is_main=False)
    connector.app.agents.require = lambda _: agent
    spec = replace(rig.spec, member='worker')
    rig.desired.upsert_harness(spec)
    monkeypatch.setattr(module.AppLocalMemberFacts, 'facts_for', lambda *args: SimpleNamespace(env_ref='env-a'))
    channel = build_worker_channel(actor=agent.uri, session_ref=str(uuid4()), mobe_home=connector.app.mobe_home,
                                   state_dir=connector.app.state_dir, authority=WorkerAuthorityPolicy(
                                       {'allowedTools': ['Read']}, 2, 'granted-policy'))
    connector(spec, channel, None, {})
    _, kwargs = rig.host.launches[0]
    assert kwargs['member'] == 'worker'
    assert kwargs['spec_digest'] == live_member_digest(connector.app, agent_id=agent.agent_id,
        member=agent.uri, env_ref='env-a', policy_digest='granted-policy', live_spec=spec)


def test_member_peer_ancestry_requires_live_generation_and_birth(rig, monkeypatch):
    import mobe.core.app.terminals.connector as module

    spec = replace(rig.spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot()
    process = launcher.start(spec)
    parents = {543201: 543202, 543202: process.pid, 543203: 1, process.pid: 1}
    monkeypatch.setattr(module, 'process_parent_pid', parents.get)
    assert connector.owns_peer(543201) and connector.owns_peer(process.pid)
    assert not connector.owns_peer(543203)
    with pytest.raises(module.DaemonRequestError):
        connector.owns_peer(543204)
    monkeypatch.setattr(module, 'process_birth_identity', lambda _: 'other-generation')
    assert not connector.owns_peer(543201)


@pytest.mark.parametrize('harness', ['claude', 'pi'])
def test_actor_confirmed_session_stays_stopped_across_ticks(rig, tmp_path, harness):
    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
    from mobe.core.runtime.harness.actor.facade import HarnessRuntimeFacade
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
    from mobe.kernel import LifecycleMutationCompleted, PortAdmission
    from tests.daemon.lifecycle.lifecycle.ports.support import _Events, _request

    rig.desired.remove_harness('claude', 'worker', 'editor')
    spec, context = _pi_launch_inputs(rig, tmp_path) if harness == 'pi' else (rig.spec, None)
    connector, launcher = rig.boot(harness, context)
    events = _Events()
    actor = HarnessRuntimeActor(launcher, event_sink=events, desired_state=rig.desired,
                                automatic_restore_allowed=connector.automatic_restore_allowed, actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    facade = HarnessRuntimeFacade(actor)
    request = _request('actor-start', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
        harness, 'worker', False, member='editor', cwd=spec.cwd, command=spec.command, args=spec.args)))
    try:
        assert actor.submit(request) is PortAdmission.ACCEPTED
        assert isinstance(events.wait(request.correlation_id), LifecycleMutationCompleted)
        row, = rig.desired.load().harnesses
        argv, _ = rig.host.launches[0]
        native_ref = json.loads(argv[-1])['sessionId'] if harness == 'pi' else argv[argv.index('--session-id') + 1]
        assert row.session_ref == native_ref
        rig.host.rows = (replace(rig.host.rows[0], evidence=TerminalEvidence.PROGRAM_ENDED),)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and rig.desired.load().harnesses[0].status == 'running':
            facade.reconcile()
            time.sleep(0.01)
        for _ in range(3):
            facade.reconcile()
        assert rig.desired.load().harnesses == (replace(row, status='stopped'),)
        assert len(rig.host.launches) == 1
    finally:
        assert actor.close_runtime(3)


def test_explicit_stop_only_addresses_its_own_live_generation(rig):
    _, launcher = rig.boot()
    process = launcher.start(rig.spec)
    live = rig.host.rows[0]
    rig.host.rows = (replace(live, launch_id=uuid4().hex),)
    process.stop()
    assert not rig.host.removed


def test_explicit_stop_removes_its_terminal_and_ends_relay(rig):
    _, launcher = rig.boot()
    process = launcher.start(rig.spec)
    live = rig.host.rows[0]
    process.stop()
    process.stop()
    assert rig.host.removed == [live] and not process.running
