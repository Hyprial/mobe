import ast
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.edge.adapters.harness.codex.interface import (
    CodexInteractiveResumePending, connect_codex_member, prepare_codex_terminals,
)
from mobe.core.edge.adapters.harness.codex.process import CodexAppServerRpcError
from mobe.core.edge.api.mcp import server
from mobe.kernel import HarnessLaunchSpec, PrivateAccessUnsupported, link_directory
from tests.support.windows_suite.private_paths import make_nonprivate


def prepare(root, *, resume=None, args=(), channel=None, **options):
    roots = SimpleNamespace(native_root=root / 'native', projection_root=root / 'projection',
                            session_root=root / 'sessions', tool_home=root / 'home')
    for directory in vars(roots).values():
        directory.mkdir(mode=0o700, exist_ok=True)
    context = SimpleNamespace(harness='codex', roots=roots, shared_credential=None,
                              model_provider=None, authority_prepared=False)
    return prepare_codex_terminals(
        HarnessLaunchSpec('codex', 'alice', False, args=args), context=context,
        command=('/bin/codex',), cwd=root, generation_dir=root,
        environment={'CODEX_HOME': str(roots.native_root), 'HOME': str(roots.tool_home), 'MOBE_WORKER_SESSION_REF': 'stale'},
        session_ref=resume, interactive_channel=channel, **options,
    )


def test_pair_owns_one_private_endpoint_and_only_tui_creates_or_resumes(tmp_path):
    endpoint = f"unix://{tmp_path / 'app.sock'}"
    fresh = prepare(tmp_path)
    assert fresh.server_argv[:3] == ('/bin/codex', '--no-daemon', 'app-server')
    assert fresh.server_argv[-2:] == ('--listen', endpoint)
    assert fresh.tui_argv[-2:] == ('--remote', endpoint)
    assert '--no-daemon' not in fresh.tui_argv and 'resume' not in fresh.tui_argv
    assert fresh.environment['CODEX_HOME'] == str(tmp_path / 'native')
    resumed = prepare(tmp_path, resume='thread-1')
    assert resumed.tui_argv[1:3] == ('resume', 'thread-1')
    assert '--ask-for-approval' not in resumed.tui_argv
    assert not (tmp_path / 'session-ref').exists()


def test_worker_shell_and_mcp_share_only_the_confirmed_native_reference(tmp_path):
    ref = tmp_path / 'session-ref'
    pair = prepare(tmp_path, channel=dict(session_ref_file=ref, actor='alice', mobe_home=tmp_path, state_dir=tmp_path))
    assert 'MOBE_WORKER_SESSION_REF' not in pair.environment
    assert pair.environment['MOBE_WORKER_SESSION_REF_FILE'] == str(ref)
    encoded = next(arg for arg in pair.server_argv if arg.startswith("mcp_servers.mobe.args="))
    args = tomllib.loads(encoded)["mcp_servers"]["mobe"]["args"]
    assert args[-2:] == ["--session-ref-file", str(ref)]
    assert not ref.exists()


def test_only_the_app_server_mounts_the_mobe_channel(tmp_path):
    ref = tmp_path / 'session-ref'
    pair = prepare(tmp_path, channel=dict(session_ref_file=ref, actor='alice', mobe_home=tmp_path, state_dir=tmp_path))
    server_mounts = [arg for arg in pair.server_argv if arg.startswith('mcp_servers.mobe.')]
    assert {arg.split('=', 1)[0] for arg in server_mounts} == {
        'mcp_servers.mobe.command', 'mcp_servers.mobe.args', 'mcp_servers.mobe.env',
        'mcp_servers.mobe.startup_timeout_sec', 'mcp_servers.mobe.tools'}
    assert '"agent-channel","--actor","alice"' in ' '.join(server_mounts)
    assert not [arg for arg in pair.tui_argv if 'mcp_servers' in arg]


MESSAGE_TOOLS = ('harness_read', 'harness_read_body', 'harness_reply', 'harness_ack', 'harness_send', 'harness_whoami',
                 'harness_targets', 'harness_progress', 'workflow_complete', 'workflow_fail')


@pytest.mark.parametrize('resume', [None, 'thread-1'])
def test_exactly_the_message_tools_run_without_a_question(tmp_path, resume):
    pair = prepare(tmp_path, resume=resume, config_args=('-c', 'mcp_servers.other.command="x"', '-c', 'mcp_servers.other.args=[]'),
                   channel=dict(session_ref_file=tmp_path / 'session-ref', actor='alice', mobe_home=tmp_path, state_dir=tmp_path))
    argv = pair.server_argv
    given = tomllib.loads('\n'.join(argv[index + 1] for index, arg in enumerate(argv) if arg == '-c'))
    assert given['mcp_servers']['mobe']['tools'] == {name: {'approval_mode': 'approve'} for name in MESSAGE_TOOLS}
    assert set(given['mcp_servers']['mobe']) == {'command', 'args', 'env', 'startup_timeout_sec', 'tools'}
    assert given['mcp_servers']['mobe']['startup_timeout_sec'] == 120
    assert given['mcp_servers']['other'] == {'command': 'x', 'args': []}
    assert 'approval_policy' not in given or resume


def test_the_named_tools_are_tools_of_the_mobe_server():
    source = Path(server.__file__).read_text(encoding='utf-8')
    tools = {node.name for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef)}
    assert set(MESSAGE_TOOLS) < tools and 'harness_admit_member' in tools - set(MESSAGE_TOOLS)


@pytest.mark.parametrize('args, policy', [((), 'on-request'), (('-a', 'untrusted'), 'untrusted')])
def test_approval_policy_asks_on_start_and_survives_resume_on_the_server(tmp_path, args, policy):
    fresh = prepare(tmp_path, args=args)
    tui = ' '.join(fresh.tui_argv)
    assert f'--ask-for-approval {policy}' in tui or f'-a {policy}' in tui
    assert not [arg for arg in fresh.server_argv if arg.startswith('approval_policy=')]
    resumed = prepare(tmp_path, resume='thread-1', args=args)
    assert not {'-a', '--ask-for-approval'} & set(resumed.tui_argv)
    assert [arg for arg in resumed.server_argv if arg.startswith('approval_policy=')] == [
        f'approval_policy="{policy}"']


def test_resume_preserves_requested_model_and_sandbox_on_the_correct_roles(tmp_path):
    pair = prepare(tmp_path, resume='exact', args=('--sandbox', 'read-only', '--model', 'native-model'))
    assert ('--model', 'native-model') == pair.tui_argv[3:5]
    assert '--sandbox' not in pair.tui_argv
    assert 'sandbox_mode="read-only"' in pair.server_argv


def test_public_or_redirected_generation_directory_is_refused(tmp_path):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    link = tmp_path / 'link'
    link_directory(private, link)
    with pytest.raises((PrivateAccessUnsupported, ValueError)):
        prepare(link)
    public = tmp_path / "public"
    public.mkdir(mode=0o700)
    make_nonprivate(public)
    with pytest.raises((PrivateAccessUnsupported, ValueError)):
        prepare(public)


def test_existing_generation_never_spawns_or_unlinks(tmp_path, monkeypatch):
    wire = Mock(closed=False)
    wire.request.return_value = {'result': {'codexHome': str(tmp_path / 'native')}}
    pair = prepare(tmp_path)
    monkeypatch.setattr(type(pair.client), '_open_connection', lambda self: wire)
    sentinel = tmp_path / 'app.sock'
    sentinel.write_text('do not unlink')
    adopted = connect_codex_member(tmp_path, cwd=tmp_path, native_root=tmp_path / 'native')
    assert adopted.pid is None
    adopted.disconnect()
    wire.close.assert_called_once()
    assert sentinel.read_text() == 'do not unlink'


def test_member_thread_requires_exactly_one_loaded_and_verified_native_thread(tmp_path):
    client = prepare(tmp_path).client
    responses = {'thread/loaded/list': {'data': ['one']}, 'thread/read': {'thread': {
        'id': 'one', 'cwd': str(tmp_path), 'canAcceptDirectInput': True,
    }}}
    client.request = Mock(side_effect=lambda method, params: responses[method])
    assert client.member_thread() == 'one'
    assert client.request.call_args.args == ('thread/read', {'threadId': 'one', 'includeTurns': False})
    for ids in ([], ['one', 'two']):
        responses['thread/loaded/list']['data'] = ids
        with pytest.raises((ValueError, CodexInteractiveResumePending, ConnectionError)):
            client.member_thread()
    responses['thread/loaded/list']['data'] = ['two']
    with pytest.raises((ValueError, ConnectionError)):
        client.member_thread(expected='one')


def test_missing_turn_history_is_only_an_exact_idle_status_not_a_completion(tmp_path):
    client = prepare(tmp_path).client
    client._discovered_thread_id = 'one'
    def read(method, params):
        if params['includeTurns']:
            raise CodexAppServerRpcError('list_turns is not supported yet')
        return {'thread': {'id': 'one', 'cwd': str(tmp_path), 'status': {'type': 'idle'}, 'turns': []}}
    client.request = read
    snapshot = client.read_thread_snapshot()
    assert snapshot['status'] == {'type': 'idle'} and 'turns' not in snapshot
    with pytest.raises(CodexAppServerRpcError):
        client.read_turn('missing')
