"""Pi interactive member preparation at the controlled SDK boundary."""

import json
import os
import shlex
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness import pi
from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.pi.extension._pi_test_support import node_environment


@pytest.fixture
def launch_inputs(tmp_path):
    workspace, native, projection, sessions, home, sdk = (
        tmp_path / name for name in ('workspace', 'native', 'projection', 'sessions', 'home', 'sdk')
    )
    for directory in (workspace, native, projection, sessions, home, sdk):
        directory.mkdir(mode=0o700)
    subprocess.run(['git', 'init', '-q', str(workspace)], check=True)
    (sdk / 'package.json').write_text('{"name":"@earendil-works/pi-coding-agent"}')
    executable = sdk / 'pi'
    executable.touch()
    roots = SimpleNamespace(native_root=native, projection_root=projection, session_root=sessions,
                            workspace_root=workspace, agent_home=home)
    context = SimpleNamespace(harness='pi', roots=roots, environment=lambda: {
        'HOME': str(home), 'PI_CODING_AGENT_DIR': str(native),
    })
    spec = HarnessLaunchSpec('pi', 'worker', False, member='operator', nickname='My Pi',
                             args=('--approve', '--offline', '--provider=openai', '--model', 'gpt-4o-mini'))
    return spec, dict(context=context, command=(str(executable),), cwd=workspace,
                      session_ref='local:pi', mode='fresh',
                      environment={'PATH': os.defpath, 'OPENAI_API_KEY': 'sample-key-private'})


@pytest.mark.parametrize('resume', [False, True])
def test_terminal_prepares_sdk_mode_session_and_native_resources(launch_inputs, tmp_path, resume):
    spec, kwargs = launch_inputs
    if resume:
        spec = replace(spec, session_ref=kwargs['session_ref'])
        kwargs['mode'] = 'resume'
    plugin = tmp_path / 'plugin.ts'
    plugin.touch()
    skills = tmp_path / 'skills'
    skills.mkdir()
    launch = prepare_pi_terminal(spec, **kwargs, extensions=(plugin,), skill_dirs=(skills,))
    opts = json.loads(launch.argv[-1])
    assert launch.argv[2] == 'run-tui'
    assert (opts['sessionId'], opts['requireExistingSession']) == ('local.pi', resume)
    assert (opts['modelProvider'], opts['model']) == ('openai', 'gpt-4o-mini')
    assert opts['additionalExtensionPaths'] == [str(pi.PI_HARNESS_ATTACH_EXTENSION), str(plugin)]
    assert opts['additionalSkillPaths'] == [str(skills)]
    assert opts['sessionName'] == 'My Pi' and opts['projectTrusted']
    assert launch.environment['PI_OFFLINE'] == '1'
    assert 'sample-key-private' not in ''.join(launch.argv)


@pytest.mark.parametrize('args', [('--approve', '--session=x'), ('--approve', '--extension', 'x'),
                                  ('--approve', '--mode', 'rpc'), ('--approve', '-r'), ()])
def test_terminal_refuses_managed_options_and_unapproved_project(launch_inputs, args):
    spec, kwargs = launch_inputs
    with pytest.raises(ValueError):
        prepare_pi_terminal(replace(spec, args=args), **kwargs)


@pytest.mark.parametrize('provider,model,args,expected', [
    (None, None, (), (None, None)),
    ('openai', 'chosen', (), ('openai', 'chosen')),
    ('openai', None, ('--model=chosen',), ('openai', 'chosen')),
    (None, 'chosen', ('--provider', 'openai'), ('openai', 'chosen')),
    (None, None, ('--model=old', '--provider', 'old', '--model', 'chosen', '--provider=openai'),
     ('openai', 'chosen')),
])
def test_terminal_model_selection(launch_inputs, provider, model, args, expected):
    spec, kwargs = launch_inputs
    launch = prepare_pi_terminal(replace(spec, model_provider=provider, model=model,
                                         args=('--approve', *args)), **kwargs)
    payload = json.loads(launch.argv[-1])
    assert (payload.get('modelProvider'), payload.get('model')) == expected


@pytest.mark.parametrize('field,option', [('model_provider', '--provider'), ('model', '--model')])
def test_terminal_rejects_duplicate_selection_sources(launch_inputs, field, option):
    spec, kwargs = launch_inputs
    with pytest.raises(ValueError, match=f'{option} was supplied both'):
        prepare_pi_terminal(replace(spec, **{field: 'same'}, args=('--approve', f'{option}=same')), **kwargs)


def test_terminal_approval_recovery_preserves_original_model_options(launch_inputs):
    spec, kwargs = launch_inputs
    kwargs['mode'] = 'resume'
    kwargs['cwd'] /= 'workspace with spaces'
    with pytest.raises(ValueError) as caught:
        prepare_pi_terminal(replace(spec, model_provider='openai', args=('--model=chosen',)), **kwargs)
    _, command, _ = str(caught.value).split('`')
    assert shlex.split(command) == [
        'mobe', 'agent', 'start', 'pi', '--name', 'worker', '--cwd', str(kwargs['cwd']),
        '--provider', 'openai', '--resume', 'local:pi', '--', '--approve', '--model=chosen',
    ]


def test_gateway_terminal_loads_only_private_model_state(launch_inputs):
    from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
    from mobe.core.runtime.ports import ModelExecution

    spec, kwargs = launch_inputs
    spec = replace(spec, args=('--approve',), model='group/work',
                   model_binding={'bindingRef': 'test', 'bindingRevision': 1})
    home = kwargs['context'].roots.agent_home
    execution = ModelExecution(spec.model, 'http://127.0.0.1:9876')
    complete = ChildEnvironmentLaunch(CompleteChildEnvironment((('MOBE_AGENT_DIR', str(home)),)),
                                      spec.name, model_execution=execution)
    launch = prepare_pi_terminal(spec, **kwargs, gateway_launch=complete)
    payload = json.loads(launch.argv[-1])
    assert (payload['modelProvider'], payload['model']) == ('magpie', spec.model)
    native = Path(payload['nativeRoot'])
    assert native.is_relative_to(home) and native != kwargs['context'].roots.native_root
    assert launch.environment['PI_CODING_AGENT_DIR'] == str(native)
    config = json.loads((native / 'models.json').read_bytes())['providers']['magpie']
    assert config['models'][0]['baseUrl'] == execution.gateway_url
    assert json.loads((native / 'settings.json').read_bytes())['defaultModel'] == spec.model


def test_terminal_checks_launch_identity(launch_inputs):
    spec, kwargs = launch_inputs
    for invalid in (replace(spec, headless=True), replace(spec, harness='claude'),
                    replace(spec, session_ref='other')):
        with pytest.raises(ValueError):
            prepare_pi_terminal(invalid, **kwargs)


@pytest.mark.parametrize('history,error', [
    ('absent', 'Pi session not found'), ('prefix', 'Pi session not found'),
    ('other-cwd', 'Pi session not found'), ('duplicates', 'Ambiguous Pi session'),
])
def test_installed_pi_resume_requires_one_exact_session(launch_inputs, history, error):
    from tests.daemon.harnesses.pi.configuration.test_pi_controlled_loader import NODE, PI, PI_ROOT

    if not NODE or not PI_ROOT:
        pytest.skip('requires the installed Pi SDK')
    spec, kwargs = launch_inputs
    spec = replace(spec, session_ref=kwargs['session_ref'])
    kwargs.update(command=(PI,), mode='resume')
    launch = prepare_pi_terminal(spec, **kwargs)
    for i in range({'absent': 0, 'prefix': 1, 'other-cwd': 1, 'duplicates': 2}[history]):
        session_id = 'local.pi.longer' if history == 'prefix' else 'local.pi'
        cwd = kwargs['cwd'].parent if history == 'other-cwd' else kwargs['cwd']
        stamp = f'2026-01-01T00:00:0{i}.000Z'
        record = {'type': 'session', 'version': 3, 'id': session_id, 'timestamp': stamp, 'cwd': str(cwd)}
        transcript = launch.session_root / f'{i}_{session_id}.jsonl'
        transcript.write_text(json.dumps(record) + '\n')
    previous = {path.name: path.read_bytes() for path in launch.session_root.glob('*.jsonl')}
    environment = node_environment(kwargs['context'].roots.agent_home, {
        **launch.environment, 'PATH': str(Path(NODE).parent),
    })
    result = subprocess.run(launch.argv, env=environment, cwd=kwargs['cwd'],
                            stdin=subprocess.DEVNULL, capture_output=True,
                            encoding='utf-8', timeout=10, check=False)
    assert result.returncode != 0 and f'{error}: local.pi' in result.stderr
    assert {path.name: path.read_bytes() for path in launch.session_root.glob('*.jsonl')} == previous


@pytest.mark.parametrize("installed", ["with its own node", "with the node of the machine", "by npm"])
def test_a_managed_pi_starts_with_the_node_its_installer_brought(launch_inputs, tmp_path, monkeypatch, installed):
    """The user's directories hold that node; the HOME of the Agent does not (#2571)."""

    spec, kwargs = launch_inputs
    agent, user = tmp_path / "agent", tmp_path / "user"
    monkeypatch.setenv("XDG_DATA_HOME", str(user))
    monkeypatch.setenv("LOCALAPPDATA", str(user))
    current = user / "pi-node" / "current"
    node = current / "node.exe" if os.name == "nt" else current / "bin" / "node"
    if installed != "with the node of the machine":
        node.parent.mkdir(parents=True)
        node.touch(mode=0o755)
    if installed != "by npm":
        package = agent / "install" / "releases" / "1.11.0" / "node_modules" / "@earendil-works" / "pi-coding-agent"
        package.mkdir(parents=True)
        (package / "package.json").write_text('{"name":"@earendil-works/pi-coding-agent"}')
        (agent / "install" / "current-version").write_text("1.11.0\n")
        (agent / "install" / "managed-install.json").write_text(
            '{"kind":"pi-managed-install","schemaVersion":1,"layout":"releases-v1"}'
        )
        (agent / "bin").mkdir()
        (agent / "bin" / "pi").touch()
        kwargs["command"] = (str(agent / "bin" / "pi"),)

    launch = prepare_pi_terminal(spec, **kwargs)

    assert launch.argv[0] == (str(node) if installed == "with its own node" else "node")
