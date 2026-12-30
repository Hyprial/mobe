"""What mobe answers for Claude before a member's first terminal start with a bound model.

Every case goes through ``prepare_launch``.  The agent home and its workspace come from
the real provisioner, so the workspace holds what mobe itself puts there (a new Git
repository) and a change of that content shows here.  ``member.questions`` holds, for
each start, whether mobe expects Claude to ask about the folder.  An Agent of an older
version may have no configuration of its own; its launch has no context and the same rules.
"""

import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.terminals.connector.prepare import prepare_launch
from mobe.core.edge.adapters.harness.claude import gateway, terminal
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
from mobe.core.runtime.agent.home.provisioner import AgentHomeProvisioner
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import MemberTerminalKey, ModelExecution
from mobe.kernel import HarnessLaunchSpec, file_modes_are_significant

ONBOARDED = {'hasCompletedOnboarding': True}
TRUSTED = {'hasTrustDialogAccepted': True}


@pytest.fixture(params=['configured', 'without-configuration'])
def member(tmp_path, monkeypatch, request):
    user = tmp_path / 'user'
    (user / '.claude').mkdir(parents=True)
    (user / '.claude' / 'settings.json').write_text('{"theme": "dark"}')
    (user / '.claude.json').write_text('{"numStartups": 3}')
    monkeypatch.setenv('HOME', str(user))
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    provisioner = AgentHomeProvisioner(tmp_path / 'mobe-home')
    receipt = provisioner.provision(actor='worker', entity_token=uuid4().hex, incumbent=None).receipt
    workspace = provisioner.ensure_workspace(receipt)
    spec = HarnessLaunchSpec('claude', 'worker', False, member='editor', command=(str(tmp_path / 'claude'),),
                             model='group/work', model_binding={'bindingRef': 'first', 'bindingRevision': 1})
    channel = build_worker_channel(actor='agent:owner:node:worker', session_ref=str(uuid4()),
                                   mobe_home=provisioner.mobe_home, state_dir=tmp_path / 'state')
    environment = {'MOBE_AGENT_DIR': receipt.path, 'HOME': str(user), 'PATH': os.defpath}

    context = SimpleNamespace(roots=SimpleNamespace(
        agent_home=Path(receipt.path), workspace_root=workspace)) if request.param == 'configured' else None
    questions = []
    def launch_of(spec):
        return ChildEnvironmentLaunch(CompleteChildEnvironment(tuple(environment.items())), channel.actor,
                                      model_execution=ModelExecution(spec.model, 'http://127.0.0.1:9876'))

    def start(cwd=workspace, spec=spec, bound=True):
        launch_id = uuid4()
        prepared = prepare_launch(
            spec, key=MemberTerminalKey('agent-a', spec.member, 'tui'), channel=channel, context=context,
            environment=dict(environment), cwd=cwd, session_ref=str(uuid4()), mode='fresh', digest='digest',
            launch_id=launch_id, directory=channel.state_dir / f'claude-member-{launch_id.hex}',
            gateway_launch=launch_of(spec) if bound else None,
        )
        questions.append(prepared.trust_question_expected)
        folder = prepared.environment.get('CLAUDE_CONFIG_DIR')
        return folder and Path(folder) / '.claude.json'

    return SimpleNamespace(start=start, spec=spec, workspace=workspace, home=Path(receipt.path), user=user,
                           environment=environment, launch_of=launch_of, questions=questions)


def saved(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def trusting(folder):
    return {**ONBOARDED, 'projects': {folder.as_posix(): TRUSTED}}


def another_model(spec):
    return replace(spec, model='group/other', model_binding={'bindingRef': 'second', 'bindingRevision': 1})


def test_first_start_answers_the_setup_page_and_the_folder_mobe_made(member):
    assert [entry.name for entry in member.workspace.iterdir()] == ['.git']
    path = member.start()
    assert saved(path) == trusting(member.workspace)
    if file_modes_are_significant():
        assert path.stat().st_mode & 0o077 == 0
    before = path.stat()
    assert member.start() == path
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_changed_model_gets_the_answers_in_its_new_directory(member):
    first = member.start()
    second = member.start(spec=another_model(member.spec))
    assert first != second
    assert saved(second) == trusting(member.workspace)
    assert member.questions == [False, False]


def test_a_changed_model_leaves_trust_to_the_user_once_the_folder_is_in_use(member):
    first = member.start()
    (member.workspace / 'notes.txt').write_text('mine')
    second = member.start(spec=another_model(member.spec))
    assert saved(second) == ONBOARDED
    assert saved(first) == trusting(member.workspace)
    assert member.questions == [False, True]
    assert sorted(path.name for path in second.parent.iterdir()) == ['.claude.json', 'settings.json']


@pytest.mark.parametrize('name', ['notes.txt', '.claude/settings.json'])
def test_the_same_directory_is_not_asked_again_when_files_appear(member, name):
    path = member.start()
    (member.workspace / name).parent.mkdir(exist_ok=True)
    (member.workspace / name).write_text('{}')
    for _ in range(2):
        assert member.start() == path
        assert saved(path) == trusting(member.workspace)
    assert member.questions == [False, False, False]


def test_the_users_own_yes_for_one_model_is_not_carried_to_another(member):
    (member.workspace / 'notes.txt').write_text('mine')
    first = member.start()
    first.write_text(json.dumps(trusting(member.workspace)))
    member.start()
    second = member.start(spec=another_model(member.spec))
    assert saved(second) == ONBOARDED and saved(first) == trusting(member.workspace)
    assert member.questions == [True, False, True]


def test_an_existing_file_only_gains_what_is_missing(member, tmp_path):
    path = member.start()
    kept = {'theme': 'light', 'numStartups': 7, 'name': '\u4f60\u597d',
            'projects': {(tmp_path / 'other').as_posix(): {'allowedTools': ['Read']}}}
    path.write_text(json.dumps(kept))
    member.start()
    assert saved(path) == {
        **kept, **ONBOARDED, 'projects': {**kept['projects'], member.workspace.as_posix(): TRUSTED}}


def test_an_existing_false_answer_to_setup_stays(member):
    path = member.start()
    path.write_text('{"hasCompletedOnboarding": false}')
    member.start()
    assert saved(path) == {**trusting(member.workspace), 'hasCompletedOnboarding': False}


@pytest.mark.parametrize('entry', [{'hasTrustDialogAccepted': False, 'lastCost': 1}, {'lastCost': 1}, None])
def test_an_existing_entry_of_the_folder_stays(member, entry):
    path = member.start()
    projects = {member.workspace.as_posix(): entry}
    path.write_text(json.dumps({'projects': projects}))
    member.start()
    assert saved(path) == {**ONBOARDED, 'projects': projects}


def test_a_project_list_of_another_shape_stays(member):
    path = member.start()
    path.write_text('{"projects": []}')
    member.start()
    assert saved(path) == {**ONBOARDED, 'projects': []}


@pytest.mark.parametrize('content', [b'', b'{', b'[]', b'\xff\xfe\x00', b'{"cost": NaN}'])
def test_a_damaged_file_stays_and_the_start_goes_on(member, content):
    path = member.start()
    path.write_bytes(content)
    assert member.start() == path
    assert path.read_bytes() == content


def test_a_linked_file_is_neither_followed_nor_replaced(member, tmp_path):
    path = member.start()
    path.unlink(missing_ok=True)
    target = tmp_path / 'target.json'
    target.write_text('{}')
    path.symlink_to(target)
    member.start()
    assert path.is_symlink() and target.read_text() == '{}'


def test_a_folder_in_place_of_the_file_does_not_stop_the_start(member):
    path = member.start()
    path.unlink(missing_ok=True)
    path.mkdir()
    assert member.start() == path
    assert path.is_dir() and not list(path.iterdir())


def test_a_failed_write_does_not_stop_the_start(member, monkeypatch):
    attempts, write = [], terminal.write_private_file_atomic

    def fail(path, data, **kwargs):
        if path.name != '.claude.json':
            return write(path, data, **kwargs)
        attempts.append(path.name)
        raise OSError('disk full')

    for module in (gateway, terminal):
        monkeypatch.setattr(module, 'write_private_file_atomic', fail)
    path = member.start()
    assert attempts == ['.claude.json', '.claude.json']
    assert not path.exists() and member.questions == [True]


def test_a_folder_the_user_named_is_left_to_the_user(member, tmp_path):
    mine = tmp_path / 'mine'
    mine.mkdir()
    assert saved(member.start(cwd=mine)) == ONBOARDED


def test_another_folder_of_the_agent_home_is_left_to_the_user(member):
    folder = member.home / 'empty'
    folder.mkdir()
    assert saved(member.start(cwd=folder)) == ONBOARDED


@pytest.mark.parametrize('case', ['workspace-is-a-link', 'link-to-workspace', 'through-a-linked-home', 'with-dots'])
def test_a_link_or_another_spelling_is_left_to_the_user(member, tmp_path, case):
    workspace, link = member.workspace, tmp_path / 'link'
    cwd = {'workspace-is-a-link': workspace, 'link-to-workspace': link, 'through-a-linked-home': link / 'workspace',
           'with-dots': member.home / 'state' / '..' / 'workspace'}[case]
    if case == 'workspace-is-a-link':
        mine = tmp_path / 'mine'
        mine.mkdir()
        shutil.rmtree(workspace)
        workspace.symlink_to(mine, target_is_directory=True)
    elif case != 'with-dots':
        link.symlink_to(workspace if case == 'link-to-workspace' else member.home, target_is_directory=True)
    assert cwd.is_dir()
    assert saved(member.start(cwd=cwd)) == ONBOARDED


def test_a_workspace_without_a_repository_is_still_empty(member):
    shutil.rmtree(member.workspace / '.git')
    assert saved(member.start()) == trusting(member.workspace)


@pytest.mark.parametrize('name', ['notes.txt', '.hidden', '.claude/settings.json', '.mcp.json', 'folder/',
                                  '.git/index', '.git/hooks/pre-commit', '.git/refs/heads/main'])
def test_a_workspace_with_content_is_left_to_the_user(member, name):
    path = member.workspace / name
    if name.endswith('/'):
        path.mkdir()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}')
    assert saved(member.start()) == ONBOARDED


@pytest.mark.parametrize('line', ['\tfsmonitor = ./run-me', '\thooksPath = /elsewhere', '[include]\n\tpath = more'])
def test_a_changed_repository_configuration_is_left_to_the_user(member, line):
    with (member.workspace / '.git' / 'config').open('a') as config:
        config.write(f'{line}\n')
    assert saved(member.start()) == ONBOARDED


@pytest.mark.parametrize('case', ['file', 'link', 'link-inside'])
def test_a_replaced_repository_is_left_to_the_user(member, tmp_path, case):
    marker, moved = member.workspace / '.git', tmp_path / 'moved'
    if case == 'link-inside':
        (marker / 'info').rename(moved)
        (marker / 'info').symlink_to(moved, target_is_directory=True)
    else:
        marker.rename(moved)
        if case == 'file':
            marker.write_text(f'gitdir: {moved}\n')
        else:
            marker.symlink_to(moved, target_is_directory=True)
    assert saved(member.start()) == ONBOARDED


def test_without_a_bound_model_nothing_is_answered(member):
    unbound = replace(member.spec, model=None, model_binding=None)
    assert member.start(spec=unbound, bound=False) is None
    assert not list(member.home.rglob('.claude.json'))


def test_a_background_start_gets_no_answers(member):
    spec = replace(member.spec, headless=True)
    environment, _ = gateway.gateway_environment(spec, member.launch_of(spec), dict(member.environment))
    assert sorted(path.name for path in Path(environment['CLAUDE_CONFIG_DIR']).iterdir()) == ['settings.json']


def test_the_users_own_claude_files_stay(member):
    path = member.start()
    assert saved(path)['hasCompletedOnboarding'] is True
    assert not path.is_relative_to(member.user)
    files = {item.relative_to(member.user).as_posix(): item.read_text()
             for item in member.user.rglob('*') if item.is_file()}
    assert files == {'.claude/settings.json': '{"theme": "dark"}', '.claude.json': '{"numStartups": 3}'}
