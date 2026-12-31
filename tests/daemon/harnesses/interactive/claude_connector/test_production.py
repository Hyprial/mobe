"""Production Claude connector lifecycle through the HarnessLauncher dispatch table."""
from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import json
import os
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.actors.resume_support import _ResumeSupportMixin
from mobe.core.app.terminals.client import TerminalStatus
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import HarnessLaunchSpec, secure_private_directory
from tests.daemon.inbox.authority.full_writer.support import authority as authority


class Supervisor:
    def __init__(self):
        self.rows = ()
        self.launches = []
        self.removed = []
        self.status = {}
        self.started_ms = time.time_ns() // 1_000_000
        self.watchers = []
        self.sent = []

    def member_status(self, observed):
        return self.status.get(observed.launch_id)

    def member_started_ms(self, observed):
        live = any(row == observed and row.evidence is TerminalEvidence.LIVE for row in self.rows or ())
        return self.started_ms if live and self.status.get(observed.launch_id) is None else None

    def member_records(self):
        if self.rows is None:
            return None
        records = {}
        for row in self.rows:
            if row.evidence is TerminalEvidence.LIVE:
                state, kind, since = self.status.get(row.launch_id, (None, None, None))
                records[row.key] = SimpleNamespace(address=row.ref, state='live', status_ms=since,
                                                   status=TerminalStatus(state, kind) if state else None)
        return records

    def watch(self, changed):
        self.watchers.append(changed)
        return lambda: self.watchers.remove(changed)

    def report(self, launch_id, state, kind=None, since=1):
        self.status[launch_id] = (state, kind, since)
        for changed in tuple(self.watchers):
            changed(None)

    def require_client(self):
        return self

    def terminal_send(self, address, text, *, only_if=None, timeout=None):
        live = [row for row in self.rows if row.ref == address and row.evidence is TerminalEvidence.LIVE]
        assert len(live) == 1 and self.status[live[0].launch_id][0] != 'blocked'
        self.sent.append((address, text))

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

    def close_for_daemon_shutdown(self):
        """This host has no background reader to join and keeps terminals across daemon restarts."""

    def stop_member_terminal(self, row, *, ended_only=False):
        current = next(r for r in self.rows if r.ref == row.ref and r.launch_id == row.launch_id)
        if ended_only:
            assert current.evidence is not TerminalEvidence.LIVE
        self.removed.append(current)
        self.rows = tuple(r for r in self.rows if r != current)


@pytest.fixture
def rig(tmp_path_factory, authority, monkeypatch):
    from mobe.core.app.terminals.connector import MemberTerminalConnector

    tmp_path = tmp_path_factory.mktemp('hc').resolve()
    agent_home = secure_private_directory(tmp_path / 'agent-home', create=True)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    for variable in ('CLAUDE_CONFIG_DIR', 'PI_CODING_AGENT_DIR', 'CODEX_HOME'):
        monkeypatch.delenv(variable, raising=False)
    logged = []
    desired = DesiredStateStore(tmp_path / 'state' / 'desired.json')
    bindings = desired.model_binding_store
    for member_id, harness_name in (('editor', 'claude'), ('second', 'codex'), ('agent:owner:node:worker', 'claude')):
        cfg = {'schemaVersion': 2, 'model': 'group/work', 'harness': harness_name, 'intentDigest': '0' * 64}
        prepared = bindings.prepare('durable-id', member_id, f'seed-{member_id}', 0, cfg)
        bindings.finalize('durable-id', member_id, f'seed-{member_id}', prepared.request_digest, 0)
    agent = SimpleNamespace(
        agent_id='durable-id', actor='worker', uri='agent:owner:node:worker', is_main=False, capabilities={},
        config=None,
    )
    app = SimpleNamespace(
        agents=SimpleNamespace(require=lambda _: agent, get=lambda _: agent, find_destroy_plan=lambda _: None),
        _agent_address=lambda name, owner=None: name,
        desired_state=desired, state_dir=tmp_path / 'state', mobe_home=tmp_path, epoch='epoch',
        stop_event=Event(), _member_terminal_bindings={}, _agent_liveness=SimpleNamespace(binding=lambda _: None),
        _canonical_harness_uri=lambda name, spec: 'agent:owner:node:worker',
        _log=lambda level, component, event, **fields: logged.append((event, fields)),
        _agent_session_domains=SimpleNamespace(agent=SimpleNamespace(resolve_workspace_path=lambda _: tmp_path)),
        _agent_registry=SimpleNamespace(home_receipt=lambda _name: SimpleNamespace(path=agent_home)),
    )
    app._require_resumable_session = partial(_ResumeSupportMixin._require_resumable_session, app)
    app._check_launch_resumable_session = partial(_ResumeSupportMixin._check_launch_resumable_session, app)
    app._has_saved_session = partial(_ResumeSupportMixin._has_saved_session, app)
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
        return connector, HarnessLauncher(interactive_connectors={harness: connector}, worker_channel_factory=channel, python_delivery_gate=python_worker_delivery_gate)

    yield SimpleNamespace(boot=boot, spec=spec, desired=desired, host=supervisor, app=app, logged=logged)
    for connector in connectors:
        connector.close()


@pytest.mark.parametrize('member', ['worker', 'editor'])
def test_first_handover_fences_only_default_member_until_stop_even_after_reboot(rig, member, monkeypatch):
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
    assert process.running and process.dispatch_ready and process._current() == process.binding
    rig.host.report(process.observed.launch_id, 'idle')
    notices = connector.notices
    monkeypatch.setattr(notices, '_unread', lambda _: True)
    monkeypatch.setattr(notices, '_work', lambda _: None)
    notices.arrived(agent.uri)
    assert connector.automatic_restore_allowed(durable)
    subject = Subject('issuer', 'uid', 'owner', 'node', agent.uri, 'born', 'worker')
    route = HostRoute('installation', 'member', 'route', 'grant-1')
    proposed = subject.assignment(route, 'version', bytes(32))
    choice = Selections(app.state_dir).begin(Intent(subject, 'switch', None, 'original', proposed), retire=True)
    assert choice.phase == 'stopping'
    assert process.running and not rig.host.removed
    notices._run(agent.uri)
    assert len(rig.host.sent) == int(member == 'editor')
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
        monkeypatch.setattr('mobe.core.runtime.harness.runtime.launcher.shutil.which', lambda path: path)
        with pytest.raises(PermissionError, match="reserved for handover"):
            restarted.start(durable)
    else:
        assert restarted.start(durable).running
    assert not rig.host.removed and len(rig.host.launches) == 1


def save_claude_session(spec, home=None):
    from mobe.core.runtime.ports.interface import claude_project_dir_name

    path = Path(home or Path.home()) / '.claude' / 'projects' / claude_project_dir_name(spec.cwd) / f'{spec.session_ref}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{}\n')
    return path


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
    assert argv[argv.index('--permission-mode') + 1] == 'auto' and kwargs['cwd'] == str(Path(rig.spec.cwd).resolve())
    assert kwargs['env']['MOBE_WORKER_ACTOR'] == 'agent:owner:node:worker'
    cfg = Path(argv[argv.index('--mcp-config') + 1])
    args = json.loads(cfg.read_bytes())['mcpServers']['mobe']['args']
    assert args[:3] == ['-P', '-m', 'mobe.core.edge.api.mcp.entry']
    assert args[3:] == ['agent-channel', '--actor', 'agent:owner:node:worker', '--session-ref', process.session_ref]
    assert not process.dispatch_ready and process._current() is None
    durable = replace(rig.spec, session_ref=process.session_ref)
    assert rig.desired.confirm_harness_lifecycle(request.attempt_token, provenance.resource_token, durable)
    assert process.running and process.dispatch_ready and process._current() == process.binding
    facts = process.read_run_facts()
    assert facts.known is False and facts.terminal_observed and facts.terminal_status is None
    rig.host.status[process.observed.launch_id] = ('blocked', 'auth', 74)
    facts = process.read_run_facts()
    assert (facts.terminal_status, facts.terminal_status_kind, facts.terminal_status_since_ms) == ('blocked', 'auth', 74)
    for state, count in (('working', 1), ('idle', 0), ('done', 0), ('error', 0)):
        rig.host.status[process.observed.launch_id] = (state, None, 80)
        facts = process.read_run_facts()
        assert facts.known and facts.running and (facts.open_count, facts.since_ms) == (count, 80)
    connector.close()
    assert process.read_run_facts().terminal_status is None
    assert cfg.exists() and not rig.host.removed
    next_connector, restarted = rig.boot()
    adopted = restarted.start(durable)
    assert len(rig.host.launches) == 1 and adopted.session_ref == process.session_ref
    rig.host.rows = (replace(rig.host.rows[0], evidence=TerminalEvidence.PROGRAM_ENDED),)
    assert not adopted.running
    assert not cfg.exists()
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
        child_environment_factory=complete, python_delivery_gate=python_worker_delivery_gate)
    spec = replace(rig.spec, session_ref=retained)
    if retained:
        save_claude_session(spec)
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
        python_delivery_gate=python_worker_delivery_gate)
    launcher.start(rig.spec)
    environment = rig.host.launches[0][1]['env']
    assert {name: environment.get(name) for name in names} == expected
    assert environment['HOME'] == base['HOME']


def _pi_launch_inputs(rig, tmp_path):
    import subprocess

    home, workspace, native, sessions, projection, programs = (
        tmp_path.resolve() / name for name in ('home', 'workspace', 'native', 'sessions', 'projection', 'programs')
    )
    for path in (home, workspace, native, sessions, projection, programs):
        path.mkdir(mode=0o700)
    subprocess.run(['git', 'init', '-q', str(workspace)], check=True)
    binary = programs / 'pi'
    binary.touch(mode=0o700)
    context = SimpleNamespace(harness='pi', roots=SimpleNamespace(
        workspace_root=workspace, native_root=native, projection_root=projection,
        session_root=sessions, agent_home=home,
    ), environment=lambda: {'HOME': str(home), 'PI_CODING_AGENT_DIR': str(native)})
    spec = replace(rig.spec, harness='pi', cwd=str(workspace), command=(str(binary),),
                   args=('--approve', '--offline'))
    return spec, context


def test_pi_member_launch_survives_adoption(rig, tmp_path):
    spec, context = _pi_launch_inputs(rig, tmp_path)
    spec = replace(spec, session_ref='pi-session-' + uuid4().hex * 2)
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot('pi', context)
    process = launcher.start(spec)
    argv, launch = rig.host.launches[0]
    assert argv[0] == spec.command[0] and argv[argv.index('--session-id') + 1] == spec.session_ref
    assert Path(argv[argv.index('-e') + 1]).name == 'pi_mobe.ts'
    assert 'MOBE_PI_MEMBER_CONFIG' not in launch['env'] and launch['env']['MOBE_PI_TERMINAL'] == '1'
    assert launch['env']['MOBE_WORKER_SESSION_REF'] == spec.session_ref
    assert launch['env']['PI_CODING_AGENT_DIR'] == str(context.roots.native_root)
    directory = process.directory
    connector.close()
    assert directory.exists()
    replacement, launcher = rig.boot('pi', context)
    adopted = launcher.start(spec)
    assert adopted.binding == process.binding and len(rig.host.launches) == 1
    rig.host.rows = (replace(adopted.observed, evidence=TerminalEvidence.PROGRAM_ENDED),)
    assert not adopted.running and not replacement.automatic_restore_allowed(spec)
    assert not directory.exists()


@pytest.mark.parametrize('text', ["You are member 'editor'.", None])
@pytest.mark.parametrize('harness', ['claude', 'pi'])
def test_the_start_text_follows_the_channel_text(rig, tmp_path, monkeypatch, harness, text):
    from mobe.core.app.terminals import connector as module

    asked = []

    def start_text(app, agent, member):
        asked.append((agent.agent_id, member))
        return text

    monkeypatch.setattr(module, 'member_start_text', start_text)
    spec, context = _pi_launch_inputs(rig, tmp_path) if harness == 'pi' else (rig.spec, None)
    spec = replace(spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    _, launcher = rig.boot(harness, context)
    launcher.start(spec)
    argv, _ = rig.host.launches[0]
    if harness == 'pi':
        first, *rest = (argv[index + 1] for index, token in enumerate(argv) if token == '--append-system-prompt')
    else:
        first, *rest = argv[argv.index('--append-system-prompt') + 1].split('\n\n')
    assert 'harness_read' in first and rest == ([text] if text else [])
    assert asked == [('durable-id', 'editor')]


def assert_one_line_after_the_first_state(host, process):
    """For a started member whose unread messages the connector was told about before the start."""
    from mobe.core.app.terminals.notices import NOTICE

    assert process.running and process.dispatch_ready
    time.sleep(0.1)
    assert host.sent == []
    host.report(process.observed.launch_id, 'idle')
    deadline = time.monotonic() + 5
    while not host.sent and time.monotonic() < deadline:
        time.sleep(0.01)
    host.report(process.observed.launch_id, 'working')
    host.report(process.observed.launch_id, 'done')
    time.sleep(0.1)
    assert host.sent == [(process.observed.ref, NOTICE)]


@pytest.mark.parametrize('harness', ['claude', 'pi'])
def test_a_member_with_unread_messages_gets_one_line_after_its_first_state(rig, tmp_path, harness):
    spec, context = _pi_launch_inputs(rig, tmp_path) if harness == 'pi' else (rig.spec, None)
    spec = replace(spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot(harness, context)
    connector.notices._pending = {'agent:owner:node:worker'}.__contains__
    assert_one_line_after_the_first_state(rig.host, launcher.start(spec))


def _started(rig):
    spec = replace(rig.spec, session_ref=str(uuid4()))
    rig.desired.upsert_harness(spec)
    return rig.boot()[1].start(spec)


def test_a_member_without_a_state_is_starting_and_later_silent(rig):
    process = _started(rig)

    def shown():
        facts = process.read_run_facts()
        assert not facts.known and facts.terminal_status is None
        return facts.terminal_status_kind

    assert shown() == 'starting'
    rig.host.started_ms -= 120_000
    assert shown() == 'starting'
    rig.host.started_ms -= 11_000
    assert shown() == 'silent'
    rig.host.status[process.observed.launch_id] = ('idle', None, 80)
    assert process.read_run_facts().terminal_status == 'idle'
    del rig.host.status[process.observed.launch_id]
    assert shown() is None


def test_a_closed_member_has_no_reason_to_wait(rig):
    process = _started(rig)
    process.connector.close()
    assert process.read_run_facts().terminal_status_kind is None


@pytest.mark.parametrize('expected', [True, False, None])
def test_the_start_answer_names_the_folder_question_of_claude(rig, monkeypatch, expected):
    from mobe.core.app.terminals.connector import prepare

    real = prepare.prepare_claude_terminal
    monkeypatch.setattr(prepare, 'prepare_claude_terminal',
                        lambda *args, **options: replace(real(*args, **options), trust_question_expected=expected))
    process = _started(rig)
    assert process.startup_warnings == ((
        '等你在终端里确认是否信任这个文件夹。请在运行它的电脑上执行 mobe agent tui attach worker --member editor',
    ) if expected else ())
    assert process.read_run_facts().terminal_status_kind == 'starting'
    rig.host.status[process.observed.launch_id] = ('blocked', 'trust', 80)
    process.read_run_facts()
    assert bool(process.startup_warnings) is bool(expected)
    rig.host.status[process.observed.launch_id] = ('idle', None, 90)
    process.read_run_facts()
    assert process.startup_warnings == ()


def test_a_text_added_by_the_launcher_stays_when_the_folder_question_is_answered(rig):
    process = _started(rig)
    process.launch_warnings, process.trust_warnings = ('from the start',), ('asks about the folder',)
    process.startup_warnings = (*process.startup_warnings, 'one setting was not passed')
    assert sorted(process.startup_warnings) == [
        'asks about the folder', 'from the start', 'one setting was not passed']
    rig.host.status[process.observed.launch_id] = ('idle', None, 90)
    process.read_run_facts()
    assert process.startup_warnings == ('from the start', 'one setting was not passed')


def test_resume_host_loss_and_stale_exit(rig):
    spec = replace(rig.spec, session_ref=str(uuid4()))
    saved = save_claude_session(spec)
    rig.desired.upsert_harness(spec)
    connector, launcher = rig.boot()
    process = launcher.start(spec)
    argv, _ = rig.host.launches[0]
    assert argv[argv.index('--resume') + 1] == spec.session_ref and not rig.app._new_conversations
    live = rig.host.rows[0]
    rig.host.rows = None
    assert process.running and process.liveness().state == 'unknown'
    rig.host.rows = (replace(live, evidence=TerminalEvidence.HOST_LOST),)
    assert not process.running and connector.automatic_restore_allowed(spec)
    connector.app.agents.find_destroy_plan = lambda key: object() if key == spec.name else None
    assert not connector.automatic_restore_allowed(spec)
    connector.app.agents.find_destroy_plan = lambda _: None
    saved.unlink()
    replacement = launcher.start(spec)
    argv, _ = rig.host.launches[-1]
    assert '--resume' not in argv and argv[argv.index('--session-id') + 1] == spec.session_ref
    assert rig.app._new_conversations == {'worker'}
    assert [fields['previousSessionRef'] for event, fields in rig.logged
            if event == 'member.terminal.new_conversation'] == [spec.session_ref]
    second = rig.host.rows[-1]
    rig.desired.remove_harness('claude', 'worker', 'editor')
    rig.desired.upsert_harness(spec)
    rig.host.rows = (replace(second, evidence=TerminalEvidence.PROGRAM_ENDED),)
    assert not replacement.running
    assert rig.desired.load().harnesses == (spec,)


MESSAGE_RULES = [f'mcp__mobe__{name}' for name in (
    'harness_read', 'harness_read_body', 'harness_reply', 'harness_ack', 'harness_send', 'harness_whoami',
    'harness_targets', 'harness_progress', 'workflow_complete', 'workflow_fail')]


@pytest.mark.parametrize('options,allow,deny', [
    (None, ['mcp__mobe__harness_delegate', 'mcp__mobe__harness_admit_member'], []),
    ({'allowedTools': ['Read'], 'disallowedTools': ['mcp__mobe__harness_send', 'Bash(rm:*)']},
     ['Read'], ['mcp__mobe__harness_send', 'Bash(rm:*)']),
    ({'allowedTools': ['Bash(mobe:*)', 'mcp__mobe__harness_delegate']}, ['Bash(mobe:*)', 'mcp__mobe__harness_delegate'], []),
])
def test_every_claude_start_adds_exactly_mobes_message_tools_to_its_rules(rig, options, allow, deny):
    from mobe.core.runtime.harness.worker_channel import WorkerAuthorityPolicy

    connector, _ = rig.boot()
    authority = None if options is None else WorkerAuthorityPolicy(options, 1, 'policy')
    channel = build_worker_channel(actor='agent:owner:node:worker', session_ref=str(uuid4()),
                                   mobe_home=connector.app.mobe_home, state_dir=connector.app.state_dir, authority=authority)
    connector(rig.spec, channel, None, {})
    argv, _ = rig.host.launches[0]
    settings = json.loads(Path(argv[argv.index('--settings') + 1]).read_text())
    assert sorted(settings['permissions']['allow']) == sorted([*allow, *MESSAGE_RULES])
    assert settings['permissions']['deny'] == deny
    assert argv[argv.index('--permission-mode') + 1] == 'auto'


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
        native_ref = argv[argv.index('--session-id') + 1]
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
