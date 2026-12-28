"""The one command a Codex member starts with, and which session file is its own."""

import json
import subprocess
import sys
import tomllib
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness.codex.interface import new_codex_sessions, prepare_codex_terminals
from mobe.core.runtime.ports import ModelExecution
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from mobe.kernel import HarnessLaunchSpec


def prepare(root, *, resume=None, args=(), cwd=None, workspace=None, model=None, **options):
    root = root.resolve()
    roots = SimpleNamespace(native_root=root / 'native', tool_home=root / 'home', workspace_root=workspace or root / 'work')
    for directory in (roots.native_root, roots.tool_home, root / 'work'):
        directory.mkdir(mode=0o700, exist_ok=True)
    return prepare_codex_terminals(
        HarnessLaunchSpec('codex', 'alice', False, args=args, model=model), command=('/bin/codex',), cwd=cwd or root / 'work',
        context=SimpleNamespace(harness='codex', roots=roots),
        environment={'CODEX_HOME': str(roots.native_root), 'HOME': str(roots.tool_home), 'MOBE_WORKER_SESSION_REF': 'stale',
                     'TERM': 'dumb', 'COLORTERM': '', 'TERM_PROGRAM': 'other'},
        interactive_channel=dict(session_ref_file=root / 'session-ref', actor='alice', mobe_home=root, state_dir=root),
        session_ref=resume, **options,
    )


def settings(command):
    argv = command.argv
    return tomllib.loads('\n'.join(argv[index + 1] for index, arg in enumerate(argv) if arg == '-c'))


def test_a_fresh_and_a_resumed_member_differ_only_in_the_session(tmp_path):
    fresh, resumed = prepare(tmp_path), prepare(tmp_path, resume='thread-1')
    assert fresh.argv[:2] == ('/bin/codex', '-c') and 'app-server' not in fresh.argv
    assert '--remote' not in fresh.argv
    assert resumed.argv == ('/bin/codex', 'resume', *fresh.argv[1:], 'thread-1')
    assert settings(fresh)['check_for_update_on_startup'] is False


def test_the_inbox_tools_and_the_shell_share_one_reference_file(tmp_path):
    command = prepare(tmp_path)
    server = settings(command)['mcp_servers']['mobe']
    reference = str(tmp_path.resolve() / 'session-ref')
    assert server['args'][-2:] == ['--session-ref-file', reference]
    assert command.env['MOBE_WORKER_SESSION_REF_FILE'] == reference
    assert 'MOBE_WORKER_SESSION_REF' not in {**command.env, **server['env']}


def test_exactly_the_message_tools_run_without_a_question(tmp_path):
    given = settings(prepare(tmp_path))['mcp_servers']
    assert set(given) == {'mobe'} and 'default_tools_approval_mode' not in given['mobe']
    assert set(given['mobe']) == {'command', 'args', 'env', 'startup_timeout_sec', 'tools'}
    assert given['mobe']['startup_timeout_sec'] == 120
    assert given['mobe']['tools'] == {name: {'approval_mode': 'approve'} for name in MOBE_MESSAGE_TOOLS}
    assert not {'harness_delegate', 'harness_admit_member'} & set(given['mobe']['tools'])


def test_a_tool_the_user_switched_off_is_not_switched_on(tmp_path):
    native = tmp_path / 'native'
    native.mkdir(mode=0o700)
    (native / 'config.toml').write_text('[mcp_servers.mobe]\ndisabled_tools = ["harness_send"]\n')
    given = settings(prepare(tmp_path))['mcp_servers']['mobe']
    assert not {'disabled_tools', 'enabled_tools'} & set(given)


def test_the_terminal_identity_is_left_to_hc(tmp_path):
    assert not {'TERM', 'COLORTERM', 'TERM_PROGRAM'} & set(prepare(tmp_path).env)


def test_what_the_agents_own_config_says_becomes_arguments(tmp_path):
    native = tmp_path / 'native'
    native.mkdir(mode=0o700)
    (native / 'config.toml').write_text(
        'model = "own-model"\nmodel_provider = "mine"\nsandbox_mode = "read-only"\ndeveloper_instructions = "Own text"\n'
        '[model_providers.mine]\nexperimental_bearer_token = "private"\n')
    command = prepare(tmp_path, instructions='Added text')
    given = settings(command)
    assert (given['model'], given['model_provider']) == ('own-model', 'mine')
    assert given['developer_instructions'] == 'Own text\n\nAdded text'
    assert command.argv[command.argv.index('--sandbox') + 1] == 'read-only' and 'sandbox_mode' not in given
    assert 'private' not in ' '.join(command.argv)
    assert settings(prepare(tmp_path, args=('--model', 'typed')))['model'] == 'typed'
    assert settings(prepare(tmp_path, args=('--model', 'typed'), model='chosen'))['model'] == 'chosen'


def test_instructions_with_any_text_stay_valid_toml(tmp_path):
    text = 'Zeile "eins"\n\u6210\u5458 \U0001f600'
    assert settings(prepare(tmp_path, instructions=text))['developer_instructions'] == text


def test_an_own_config_that_cannot_be_read_is_left_to_codex(tmp_path):
    (tmp_path / 'native').mkdir(mode=0o700)
    (tmp_path / 'native' / 'config.toml').write_text('not toml [')
    assert 'workspace-write' in prepare(tmp_path).argv


def test_a_magpie_model_is_given_whole_and_in_its_own_home(tmp_path, monkeypatch):
    from mobe.core.edge.adapters.harness.codex.launch import gateway

    root = tmp_path / 'bound'
    root.mkdir(mode=0o700)
    monkeypatch.setattr(gateway, 'execution_directory', lambda spec, launch: root)
    command = prepare(tmp_path, model='group/work', gateway_launch=SimpleNamespace(
        model_execution=ModelExecution('group/work', 'http://127.0.0.1:9876')))
    given = settings(command)
    assert command.env['CODEX_HOME'] == str(root)
    assert (given['model'], given['model_provider']) == ('group/work', 'magpie')
    assert given['model_providers']['magpie']['base_url'] == 'http://127.0.0.1:9876/v1'
    assert given['model_catalog_json'] == str(root / 'models.json')


def test_only_the_workspace_mobe_made_is_trusted_and_only_without_project_settings(tmp_path):
    own, other = tmp_path.resolve() / 'work', tmp_path.resolve() / 'other'
    other.mkdir()
    assert settings(prepare(tmp_path))['projects'] == {str(own): {'trust_level': 'trusted'}}
    assert 'projects' not in settings(prepare(tmp_path, cwd=other))
    (own / '.codex').mkdir()
    assert 'projects' not in settings(prepare(tmp_path))


def test_the_command_says_whether_codex_will_ask_about_the_folder(tmp_path):
    own, other = tmp_path.resolve() / 'work', tmp_path.resolve() / 'other'
    for folder in (own, other):
        folder.mkdir(mode=0o700)
        (folder / '.git').mkdir()
        (folder / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
    assert prepare(tmp_path).trust_question_expected is False
    assert prepare(tmp_path, cwd=other).trust_question_expected is True
    (tmp_path / 'native' / 'config.toml').write_text(
        f'[projects.{json.dumps(str(other))}]\ntrust_level = "trusted"\n')
    assert prepare(tmp_path, cwd=other).trust_question_expected is False


def test_a_workspace_that_became_a_link_is_not_trusted(tmp_path):
    other, link = tmp_path.resolve() / 'other', tmp_path.resolve() / 'link'
    other.mkdir()
    link.symlink_to(other)
    assert 'projects' not in settings(prepare(tmp_path, cwd=link, workspace=link))


@pytest.mark.parametrize('change', [{'resume': ''}, {'resume': '--last'}, {'config_args': ('-c', 'model="x"')}])
def test_inconsistent_input_is_refused(tmp_path, change):
    with pytest.raises(ValueError):
        prepare(tmp_path, **change)


def rollout(root, name, *, cwd, source='cli', text=None):
    path = root / 'sessions' / '2026' / '12' / '25' / f'rollout-{name}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({'type': 'session_meta', 'payload': {'id': name, 'cwd': str(cwd), 'source': source}})
    path.write_text((line if text is None else text) + '\n{"later": 1}\n')
    return path.name


def test_a_session_is_a_new_main_session_of_the_same_folder(tmp_path):
    cwd = tmp_path.resolve()
    assert new_codex_sessions(str(tmp_path), str(cwd), []) == []
    old = rollout(tmp_path, 'old', cwd=cwd)
    rollout(tmp_path, 'elsewhere', cwd=cwd / 'other')
    rollout(tmp_path, 'helper', cwd=cwd, source={'subagent': 'review'})
    assert new_codex_sessions(str(tmp_path), str(cwd), [old]) == []
    rollout(tmp_path, 'mine', cwd=cwd)
    assert new_codex_sessions(str(tmp_path), str(cwd), [old]) == ['mine']
    rollout(tmp_path, 'second', cwd=cwd)
    assert new_codex_sessions(str(tmp_path), str(cwd), [old]) == ['mine', 'second']


@pytest.mark.parametrize('text', ['', '{"payload": {"id"', '[]', '{"payload": {}}'])
def test_a_half_written_file_delays_the_answer(tmp_path, text):
    cwd = tmp_path.resolve()
    rollout(tmp_path, 'mine', cwd=cwd)
    rollout(tmp_path, 'half', cwd=cwd, text=text)
    assert new_codex_sessions(str(tmp_path), str(cwd), []) == []


def test_the_terminal_start_loads_no_app_server_and_no_turn_code():
    code = ('import sys; import mobe.core.edge.adapters.harness.codex.interface; print("\\n".join(sys.modules))')
    loaded = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True).stdout.split()
    assert 'mobe.core.edge.adapters.harness.codex.interface' in loaded
    codex = 'mobe.core.edge.adapters.harness.codex.'
    refused = (codex + 'app_server', codex + 'client', codex + 'carrier', 'mobe.core.runtime.harness.streaming',
               'mobe.core.runtime.harness.turn_delivery.turn')
    assert not [name for name in loaded if name in refused or name.startswith(tuple(part + '.' for part in refused))]


def test_every_name_of_the_codex_package_still_resolves():
    from mobe.core.edge.adapters.harness import codex

    assert all(getattr(codex, name) is not None for name in codex.__all__)
    with pytest.raises(AttributeError):
        codex.missing_name
