"""An agy member through the production connector: home, identity, conversation and restart."""

import json
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import TerminalEvidence
from tests.daemon.harnesses.interactive.claude_connector.test_production import assert_one_line_after_the_first_state
from tests.daemon.harnesses.interactive.claude_connector.test_production import authority as authority
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig

ACTOR = 'agent:owner:node:worker'
CONVERSATION = '055a398f-db14-4c5f-abbb-1bf03f8120a7'
TOKEN = 'antigravity-oauth-token'


@pytest.fixture
def agy(rig, tmp_path, monkeypatch):
    user, agent_home, program = tmp_path / 'user', tmp_path / 'agent', tmp_path / 'agy'
    for folder in (user, agent_home, agent_home / 'secrets', agent_home / 'secrets' / 'native',
                   agent_home / 'secrets' / 'native' / 'agy'):
        folder.mkdir(mode=0o700)
    monkeypatch.setenv('HOME', str(user))
    monkeypatch.setenv('USERPROFILE', str(user))
    program.write_text('')
    program.chmod(0o700)

    inherited = {}

    def boot(context=None, agent_dir=agent_home):
        connector, _ = rig.boot('agy')

        def channel(spec):
            return build_worker_channel(
                actor=ACTOR, session_ref=spec.session_ref or str(uuid4()), mobe_home=connector.app.mobe_home,
                state_dir=connector.app.state_dir, runtime_context=context)

        def complete(_spec, worker):
            home = {} if agent_dir is None else {'MOBE_AGENT_DIR': str(agent_dir)}
            return ChildEnvironmentLaunch(environment=build_complete_child_environment(
                base={'PATH': '/usr/bin:/bin', **inherited}, generated={**worker.identity_environment(), **home},
            ), actor=worker.actor)

        return connector, HarnessLauncher(
            interactive_connectors={'agy': connector}, worker_channel_factory=channel,
            child_environment_factory=complete, python_delivery_gate=python_worker_delivery_gate)

    def member(name):
        spec = replace(rig.spec, harness='agy', member=name, command=(str(program),))
        rig.desired.upsert_harness(spec)
        return spec

    def home(name):
        return agent_home / 'state' / 'agy' / name

    return SimpleNamespace(boot=boot, member=member, home=home, agent_home=agent_home, program=program,
                           host=rig.host, desired=rig.desired, inherited=inherited, user=user)


def _store(home, conversation):
    folder = home / '.gemini' / 'antigravity-cli' / 'conversations'
    folder.mkdir(exist_ok=True)
    (folder / f'{conversation}.db').touch()


def test_a_member_starts_with_its_own_home_and_a_session_the_daemon_accepts(agy):
    spec = agy.member('editor')
    _, launcher = agy.boot()

    process = launcher.start(spec)

    argv, launch = agy.host.launches[0]
    home = agy.home('editor')
    config = json.loads((home / '.gemini' / 'config' / 'mcp_config.json').read_text())
    server = config['mcpServers']['mobe']
    assert argv == (str(agy.program), '--mode', 'auto')
    assert launch['member'] == 'editor' and launch['role'] == 'tui'
    assert launch['env']['HOME'] == str(home)
    assert launch['env']['MOBE_WORKER_ACTOR'] == ACTOR
    assert launch['env']['MOBE_WORKER_SESSION_REF'] == server['env']['MOBE_WORKER_SESSION_REF'] == process.session_ref
    assert server['args'][-2:] == ['--actor', ACTOR]
    assert process.worker_channel.session_ref == process.session_ref
    assert 'provider login agy' in ' '.join(process.startup_warnings)


@pytest.mark.parametrize('denied', [(), ('mcp__mobe__harness_send', 'Bash(rm:*)'), ('mcp__mobe',)])
def test_the_message_tools_never_ask_unless_the_member_may_not_use_them(agy, monkeypatch, denied):
    from mobe.core.app.terminals.connector import agy as module
    from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS

    real = module.prepare_agy_member
    monkeypatch.setattr(module, 'prepare_agy_member', lambda spec, *, channel, **rest: real(
        spec, channel=replace(channel, disallowed_tools=denied), **rest))
    _, launcher = agy.boot()

    launcher.start(agy.member('harness-2'))

    settings = json.loads((agy.home('harness-2') / '.gemini' / 'antigravity-cli' / 'settings.json').read_text())
    without = {(): (), ('mcp__mobe',): MOBE_MESSAGE_TOOLS}.get(denied, ('harness_send',))
    assert settings['permissions'] == {
        'allow': [f'mcp(mobe/{tool})' for tool in MOBE_MESSAGE_TOOLS if tool not in without]}


def test_a_lost_terminal_starts_again_with_the_same_session_and_conversation(agy):
    spec = agy.member('editor')
    _, launcher = agy.boot()
    first = launcher.start(spec)
    durable = replace(spec, session_ref=first.session_ref)
    agy.desired.upsert_harness(durable)
    _store(agy.home('editor'), CONVERSATION)
    live, = agy.host.rows
    agy.host.rows = (replace(live, evidence=TerminalEvidence.HOST_LOST),)
    assert not first.running

    second = launcher.start(durable)

    argv, _ = agy.host.launches[1]
    assert second.session_ref == first.session_ref
    assert argv[-2:] == ('--conversation', CONVERSATION)
    assert first.session_ref not in argv


def test_a_program_that_ended_by_itself_continues_its_conversation(agy):
    spec = agy.member('editor')
    _, launcher = agy.boot()
    first = launcher.start(spec)
    durable = replace(spec, session_ref=first.session_ref)
    agy.desired.upsert_harness(durable)
    _store(agy.home('editor'), CONVERSATION)
    live, = agy.host.rows
    agy.host.rows = (replace(live, evidence=TerminalEvidence.PROGRAM_ENDED),)
    first.stop()

    second = launcher.start(durable)

    argv, _ = agy.host.launches[1]
    assert second.session_ref == first.session_ref and argv[-2:] == ('--conversation', CONVERSATION)


def test_a_new_daemon_adopts_the_live_terminal(agy):
    spec = agy.member('editor')
    connector, launcher = agy.boot()
    first = launcher.start(spec)
    durable = replace(spec, session_ref=first.session_ref)
    agy.desired.upsert_harness(durable)
    connector.close()

    next_connector, launcher = agy.boot()
    adopted = launcher.start(durable)

    assert len(agy.host.launches) == 1
    assert adopted.binding == first.binding and adopted.startup_warnings == ()
    assert next_connector.automatic_restore_allowed(durable)
    assert not next_connector.automatic_restore_allowed(replace(durable, member='absent'))


def test_members_named_by_the_gui_are_told_about_each_other(agy):
    connector, launcher = agy.boot()
    app = connector.app
    agent = SimpleNamespace(agent_id='durable-id', actor='worker', uri=ACTOR, owner='owner', cell_id='cell', is_main=False)
    names = ('harness', 'harness-2')
    app.agents.require = lambda _: agent
    app._cell_actor_registry = SimpleNamespace(snapshot=lambda _: SimpleNamespace(
        entry_member='harness', connections=(), members=[SimpleNamespace(name=name, role='harness') for name in names]))

    for name in names:
        launcher.start(agy.member(name))

    first, second = ((agy.home(name) / '.gemini' / 'GEMINI.md').read_text() for name in names)
    assert "You are member 'harness' of Agent 'worker'" in first and "Next member: 'harness-2'" in first
    assert "You are member 'harness-2' of Agent 'worker'" in second and "Next member: 'harness'" in second


@pytest.mark.parametrize('named', [False, True], ids=['unnamed', 'named-by-the-user'])
def test_the_folders_of_a_member_are_below_its_own_home(agy, monkeypatch, named):
    names = {'XDG_CONFIG_HOME': '.config', 'XDG_DATA_HOME': '.local/share', 'XDG_STATE_HOME': '.local/state'}
    for name in names:
        monkeypatch.delenv(name, raising=False)
        if named:
            monkeypatch.setenv(name, str(agy.user / name))
            agy.inherited[name] = str(agy.user / name)
    _, launcher = agy.boot()

    launcher.start(agy.member('editor'))

    environment = agy.host.launches[0][1]['env']
    assert {name: environment.get(name) for name in names} == {
        name: str(agy.home('editor') / folder) for name, folder in names.items()}


def test_unread_messages_are_announced_in_one_line_after_the_first_state(agy):
    connector, launcher = agy.boot()
    connector.notices._pending = {ACTOR}.__contains__
    spec = replace(agy.member('editor'), session_ref=str(uuid4()))
    agy.desired.upsert_harness(spec)

    assert_one_line_after_the_first_state(agy.host, launcher.start(spec))


def test_two_members_of_one_agent_have_separate_homes(agy):
    _, launcher = agy.boot()

    for name in ('editor', 'author'):
        launcher.start(agy.member(name))

    homes = [launch['env']['HOME'] for _, launch in agy.host.launches]
    assert homes == [str(agy.home('editor')), str(agy.home('author'))]


def test_a_shared_sign_in_reaches_the_member_as_a_copy(agy, tmp_path):
    shared = tmp_path / 'user' / TOKEN
    shared.write_bytes(b'synthetic-shared')
    shared.chmod(0o600)
    (agy.agent_home / 'secrets' / 'native' / 'agy' / TOKEN).symlink_to(shared)
    context = SimpleNamespace(harness='agy', shared_credential=SimpleNamespace(target_path=shared))
    _, launcher = agy.boot(context)

    process = launcher.start(agy.member('editor'))

    copy = agy.home('editor') / '.gemini' / 'antigravity-cli' / TOKEN
    assert copy.read_bytes() == shared.read_bytes() == b'synthetic-shared'
    assert not copy.is_symlink() and process.startup_warnings == ()


@pytest.mark.parametrize(('change', 'message'), [
    ('home', 'private home'), ('program', 'install agy'),
    ('arguments', 'does not take the arguments in the saved start command'),
])
def test_a_start_that_cannot_work_says_why_and_opens_no_terminal(agy, change, message):
    spec = agy.member('editor')
    command = {'home': spec.command, 'program': (str(agy.program) + '-absent',),
               'arguments': (*spec.command, 'extra')}[change]
    spec = replace(spec, command=command)
    agy.desired.upsert_harness(spec)
    _, launcher = agy.boot(agent_dir=None if change == 'home' else agy.agent_home)

    with pytest.raises(Exception, match=message):
        launcher.start(spec)

    assert agy.host.launches == []
