"""One Codex terminal through the production connector: start, session ID, adoption, end and deletion."""

from contextlib import nullcontext
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import ProcessLivenessState
from tests.daemon.harnesses.interactive.claude_connector.test_production import assert_one_line_after_the_first_state
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.daemon.lifecycle.lifecycle.ports.support import _request


@pytest.fixture
def codex_rig(rig, tmp_path):
    """Starts one member through the connector, as the launcher and the desired-state writer would."""

    home = tmp_path.resolve() / 'codex'
    roots = SimpleNamespace(
        native_root=home / 'native',
        tool_home=home / 'home',
        workspace_root=home / 'work',
        session_root=home / 'native' / 'sessions',
    )
    for folder in vars(roots).values():
        folder.mkdir(mode=0o700, parents=True)
    context = SimpleNamespace(harness='codex', roots=roots)
    environment = {'HOME': str(roots.tool_home), 'CODEX_HOME': str(roots.native_root)}

    def boot(is_main=False):
        connector, launcher = rig.boot('codex', context)
        agent = SimpleNamespace(
            agent_id='durable-id', actor='worker', uri='agent:owner:node:worker', is_main=is_main, capabilities={},
            config=None,
        )
        connector.app.agents = SimpleNamespace(
            find_destroy_plan=lambda _: None, get=lambda _: agent, require=lambda _: agent
        )
        connector.app._agent_runtime_launch_custody = lambda _: nullcontext()
        return connector, launcher._worker_channel_factory

    def start(is_main=False, full_access=False, member='editor', connector=None, saved=None):
        spec = replace(rig.spec, harness='codex', member=member, cwd=str(roots.workspace_root),
                       command=(str(tmp_path / 'codex'),))
        request = _request(f'codex-{member}', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
            spec.harness, spec.name, False, member=member, cwd=spec.cwd, command=spec.command, session_ref=saved)))
        spec = replace(spec, session_ref=saved)
        provenance, _ = rig.desired.apply_harness_lifecycle(request)
        owner, channel = boot(is_main) if connector is None else connector
        process = owner(spec, replace(channel(spec), full_access=full_access), None, environment)
        row = replace(spec, session_ref=process.session_ref or saved)
        assert rig.desired.confirm_harness_lifecycle(request.attempt_token, provenance.resource_token, row)
        argv, launch = rig.host.launches[-1]
        return SimpleNamespace(process=process, argv=argv, launch=launch, connector=(owner, channel), spec=spec)

    def adopt():
        owner, channel = boot()
        row, = (item for item in rig.desired.load().harnesses if item.harness == 'codex')
        return owner(row, channel(row), None, environment)

    def write_session(name, cwd=roots.workspace_root):
        path = roots.native_root / 'sessions' / f'rollout-{name}.jsonl'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({'payload': {'id': name, 'cwd': str(cwd), 'source': 'cli'}}) + '\n')

    def store():
        """What the daemon's session-ref pass does."""
        rig.desired.sync_harness_session_refs({
            (process.spec.harness, process.spec.name, process.spec.member): process.session_ref
            for process in tuple(start.owner._processes) if process.session_ref})

    def begin(**options):
        member = start(**options)
        start.owner = member.connector[0]
        return member

    begin.adopt, begin.write_session, begin.store, begin.boot, begin.environment = (
        adopt, write_session, store, boot, environment)
    begin.rows = lambda: [item for item in rig.desired.load().harnesses if item.harness == 'codex']
    return begin


def test_a_member_is_one_terminal_that_is_not_kept(rig, codex_rig):
    member = codex_rig()
    assert [row.key.role for row in rig.host.rows] == ['tui']
    assert member.launch['keep'] is False and 'app-server' not in member.argv
    assert member.process.running and member.process.session_ref is None
    signing = Path(member.launch['env']['MOBE_WORKER_SESSION_REF_FILE'])
    assert signing.read_text() == member.process.worker_channel.session_ref == member.process.binding.session_ref


def test_a_member_whose_folder_codex_asks_about_waits_for_the_user_until_its_first_state(rig, codex_rig):
    folder = Path(codex_rig.environment['HOME']).parent / 'work'
    (folder / '.codex').mkdir()
    member = codex_rig()
    assert member.process.startup_warnings == (
        '等你在终端里确认是否信任这个文件夹。请在运行它的电脑上执行 mobe agent tui attach worker --member editor',)
    rig.host.started_ms -= 200_000
    facts = member.process.read_run_facts()
    assert (facts.known, facts.terminal_status, facts.terminal_status_kind) == (False, None, 'trust')
    rig.host.status[member.process.observed.launch_id] = ('idle', None, 1)
    facts = member.process.read_run_facts()
    assert (facts.terminal_status, facts.terminal_status_kind) == ('idle', None)
    assert member.process.startup_warnings == ()
    del rig.host.status[member.process.observed.launch_id]
    assert member.process.read_run_facts().terminal_status_kind is None


def test_a_member_in_a_folder_codex_does_not_ask_about_is_only_starting(rig, codex_rig):
    process = codex_rig().process
    assert process.startup_warnings == () and process.read_run_facts().terminal_status_kind == 'starting'
    rig.host.started_ms -= 131_000
    assert process.read_run_facts().terminal_status_kind == 'silent'


def test_the_terminal_does_not_inherit_the_folders_of_the_core(codex_rig):
    environment = codex_rig().launch['env']
    home = Path(environment['HOME'])
    assert (environment['XDG_CONFIG_HOME'], environment['XDG_DATA_HOME'], environment['XDG_STATE_HOME']) == (
        str(home / '.config'), str(home / '.local/share'), str(home / '.local/state'))


def test_the_start_text_of_the_member_is_a_start_argument(codex_rig, monkeypatch):
    monkeypatch.setattr('mobe.core.app.terminals.connector.codex.member_start_text',
                        lambda app, agent, member: f'You are member {member}.')
    argv = codex_rig().argv
    given, = (value for value in argv if value.startswith('developer_instructions='))
    assert argv[argv.index(given) - 1] == '-c' and given.endswith('You are member editor."')
    assert given.index('harness_ack') < given.index('You are member')


def test_a_member_is_told_what_the_line_about_a_message_asks_for(codex_rig):
    given, = (value for value in codex_rig().argv if value.startswith('developer_instructions='))
    assert '[mobe]' in given and 'Use harness_reply for requests and harness_ack for every message' in given


def test_the_session_id_is_found_later_and_stored_for_the_next_start(rig, codex_rig):
    member = codex_rig()
    signing = member.process.worker_channel.session_ref
    codex_rig.write_session('elsewhere', cwd='/')
    assert member.process.running and member.process.session_ref is None
    codex_rig.write_session('native-1')
    assert member.process.running and member.process.session_ref == 'native-1'
    codex_rig.store()
    assert [row.session_ref for row in codex_rig.rows()] == ['native-1']
    assert member.process.worker_channel.session_ref == signing != 'native-1'
    member.process.stop()
    assert not rig.host.rows and not member.process.directory.exists()
    owner, channel = codex_rig.boot()
    row, = codex_rig.rows()
    owner(row, channel(row), None, codex_rig.environment)
    argv, _ = rig.host.launches[-1]
    assert argv[1] == 'resume' and argv[-1] == 'native-1'


@pytest.mark.parametrize('found_before', [True, False])
def test_a_restarted_daemon_adopts_the_terminal_and_keeps_its_signing_reference(rig, codex_rig, found_before):
    member = codex_rig()
    signing = member.process.worker_channel.session_ref
    if found_before:
        codex_rig.write_session('native-1')
        assert member.process.running
        codex_rig.store()
    member.connector[0].close()
    assert not rig.host.removed
    adopted = codex_rig.adopt()
    assert len(rig.host.launches) == 1 and adopted.binding == member.process.binding
    assert adopted.worker_channel.session_ref == signing
    codex_rig.write_session('native-1')
    assert adopted.running and adopted.session_ref == 'native-1'


@pytest.mark.parametrize('restarted', [False, True])
def test_a_missing_session_is_replaced_and_the_new_one_is_stored(rig, codex_rig, restarted):
    member = codex_rig(saved='gone')
    assert 'resume' not in member.argv and 'gone' not in member.argv
    assert rig.app._new_conversations == {'worker'}
    process = member.process
    assert process.running and process.dispatch_ready and process.session_ref is None
    assert [row.session_ref for row in codex_rig.rows()] == ['gone']
    if restarted:
        member.connector[0].close()
        process = codex_rig.adopt()
        assert len(rig.host.launches) == 1 and process.running and process.session_ref is None
    codex_rig.write_session('native-2')
    assert process.running and process.session_ref == 'native-2'
    if not restarted:
        codex_rig.store()
        assert [row.session_ref for row in codex_rig.rows()] == ['native-2'] and process.running


def test_a_file_from_before_the_start_is_not_the_session(codex_rig):
    codex_rig.write_session('older')
    member = codex_rig()
    assert member.process.running and member.process.session_ref is None and not member.process.startup_warnings


def test_two_new_sessions_are_reported_and_not_guessed(codex_rig):
    member = codex_rig()
    codex_rig.write_session('native-1')
    codex_rig.write_session('native-2')
    assert member.process.running and member.process.session_ref is None
    warning, = member.process.startup_warnings
    assert 'native-1, native-2' in warning


def test_another_member_that_still_looks_in_the_same_folder_prevents_a_guess(codex_rig):
    first = codex_rig()
    second = codex_rig(member='second', connector=first.connector)
    codex_rig.write_session('native-1')
    assert first.process.running and second.process.running
    assert first.process.session_ref is second.process.session_ref is None
    assert first.process.startup_warnings and second.process.startup_warnings


def test_a_session_of_another_member_is_not_taken(codex_rig):
    first = codex_rig()
    codex_rig.write_session('native-1')
    assert first.process.running and first.process.session_ref == 'native-1'
    second = codex_rig(member='second', connector=first.connector)
    second.process.sessions['known'].clear()
    assert second.process.running and second.process.session_ref is None and not second.process.startup_warnings


def test_an_ended_program_keeps_its_row_until_the_session_is_stored(rig, codex_rig):
    member = codex_rig()
    codex_rig.write_session('native-1')
    rig.host.rows = (replace(rig.host.rows[0], evidence=TerminalEvidence.PROGRAM_ENDED, process_pid=None),)
    assert member.process.liveness().state is ProcessLivenessState.UNKNOWN
    codex_rig.store()
    assert member.process.liveness().state is ProcessLivenessState.DEAD
    row, = codex_rig.rows()
    assert (row.status, row.session_ref) == ('stopped', 'native-1') and not rig.host.rows


@pytest.mark.parametrize('evidence', [TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST])
def test_a_program_that_ended_while_no_daemon_ran_is_started_again(rig, codex_rig, evidence):
    member = codex_rig()
    codex_rig.write_session('native-1')
    assert member.process.running
    codex_rig.store()
    member.connector[0].close()
    rig.host.rows = (replace(rig.host.rows[0], evidence=evidence, process_pid=None),)
    again = codex_rig.adopt()
    argv, _ = rig.host.launches[-1]
    assert len(rig.host.launches) == 2 and argv[1] == 'resume' and argv[-1] == 'native-1'
    assert again.running and [row.launch_id for row in rig.host.rows] == [again.observed.launch_id]


def test_unread_messages_are_announced_in_one_line_after_the_first_state(rig, codex_rig):
    owner, channel = codex_rig.boot()
    owner.notices._pending = {'agent:owner:node:worker'}.__contains__
    assert_one_line_after_the_first_state(rig.host, codex_rig(connector=(owner, channel)).process)


@pytest.mark.parametrize('status, may_restart', [
    (None, False), (('idle', None, 1), True), (('working', None, 1), False), (('blocked', 'permission', 1), False),
])
def test_a_restart_waits_for_the_state_hc_reports(rig, codex_rig, status, may_restart):
    member = codex_rig()
    assert member.process.running and member.process.dispatch_ready
    rig.host.status[member.process.observed.launch_id] = status
    assert member.process.read_run_facts().terminal_status == (status and status[0])
    turns = member.connector[0].open_turns('durable-id', 'editor')
    assert isinstance(turns, MemberTurnSet) and turns.complete is may_restart


@pytest.mark.parametrize('fault', ['run', 'ended', 'register'])
def test_a_failed_start_leaves_nothing_behind(rig, codex_rig, monkeypatch, fault):
    owner, channel = codex_rig.boot()
    run = rig.host.ensure_running_and_run_terminal

    def fail(*args, **kwargs):
        raise RuntimeError('injected')

    def ended(argv, **kwargs):
        terminal = run(argv, **kwargs)
        rig.host.rows = tuple(replace(row, evidence=TerminalEvidence.PROGRAM_ENDED) for row in rig.host.rows)
        return terminal

    if fault == 'register':
        monkeypatch.setattr(owner, '_register', fail)
    else:
        monkeypatch.setattr(rig.host, 'ensure_running_and_run_terminal', fail if fault == 'run' else ended)
    with pytest.raises(RuntimeError, match='injected|live terminal'):
        codex_rig(connector=(owner, channel))
    assert not rig.host.rows
    assert not list(owner.app.state_dir.glob('codex-member-*'))


@pytest.mark.parametrize('evidence', [TerminalEvidence.LIVE, TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.UNKNOWN])
@pytest.mark.parametrize('harness', ['claude', 'codex'])
def test_deletion_stops_every_terminal_of_the_member_and_no_other(rig, monkeypatch, tmp_path, harness, evidence):
    from mobe.kernel import HarnessLaunchSpec
    from tests.identity.agents.registry.entity.support import _TEST_APPLICATIONS, application

    app = application(tmp_path / 'daemon')
    try:
        app.handle('agent.create', {'name': 'worker'})
        agent = app.agents.require('worker')
        app.desired_state.upsert_harness(HarnessLaunchSpec(harness, agent.actor, False, member='editor'))
        rows = tuple(ObservedTerminal(MemberTerminalKey(owner, 'editor', role), f'{owner}-{role}', evidence, 'digest', 'core',
                                      'a' * 32, process_pid=os.getpid())
                     for owner, role in ((agent.agent_id, 'tui'), (agent.agent_id, 'app-server'), ('foreign', 'tui')))
        rig.host.rows = rows
        monkeypatch.setattr(app, '_member_terminal_supervisor', rig.host, raising=False)
        monkeypatch.setattr(app, '_run_lifecycle_operation', lambda operation: app.desired_state.remove_harness(
            harness, agent.actor, 'editor'))
        if evidence is TerminalEvidence.UNKNOWN:
            with pytest.raises(RuntimeError, match='terminal service cannot be checked'):
                app._destroy_agent('worker')
            assert rig.host.rows == rows and app.agents.require('worker') is not None
        else:
            assert app._destroy_agent('worker')['destroyed']
            assert rig.host.rows == rows[2:]
    finally:
        app._member_terminal_supervisor = None
        app._close()
        app._close_home_lease()
        _TEST_APPLICATIONS.remove(app)
