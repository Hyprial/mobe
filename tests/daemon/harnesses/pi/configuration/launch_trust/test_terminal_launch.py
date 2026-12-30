"""The command that starts Pi for one interactive member."""

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness import pi
from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from mobe.kernel import HarnessLaunchSpec


@pytest.fixture
def launch_inputs(tmp_path):
    workspace, native, projection, sessions, home, programs = (
        tmp_path.resolve() / name for name in ('workspace', 'native', 'projection', 'sessions', 'home', 'programs')
    )
    for directory in (workspace, native, projection, sessions, home, programs):
        directory.mkdir(mode=0o700)
    subprocess.run(['git', 'init', '-q', str(workspace)], check=True)
    executable = programs / 'pi'
    executable.touch(mode=0o755)
    roots = SimpleNamespace(native_root=native, projection_root=projection, session_root=sessions,
                            workspace_root=workspace, agent_home=home)
    context = SimpleNamespace(harness='pi', roots=roots, environment=lambda: {
        'HOME': str(home), 'PI_CODING_AGENT_DIR': str(native),
    })
    spec = HarnessLaunchSpec('pi', 'worker', False, member='operator', nickname='My Pi', args=('--approve', '--offline'))
    return spec, dict(context=context, command=(str(executable),), cwd=workspace, session_ref='local:pi',
                      environment={'PATH': os.defpath, 'OPENAI_API_KEY': 'sample-key-private'})


def values(launch, option):
    return [launch.argv[index + 1] for index, token in enumerate(launch.argv) if token == option]


@pytest.mark.parametrize('resume', [False, True])
def test_the_installed_program_is_started_with_everything_named(launch_inputs, tmp_path, resume):
    spec, kwargs = launch_inputs
    if resume:
        spec = replace(spec, session_ref=kwargs['session_ref'])
    plugin = tmp_path / 'plugin.ts'
    plugin.touch()
    skills = tmp_path / 'skills'
    skills.mkdir()
    launch = prepare_pi_terminal(spec, **kwargs, extensions=(plugin,), skill_dirs=(skills,), start_text='You are here.')
    assert launch.argv[0] == kwargs['command'][0] and launch.cwd == kwargs['cwd']
    assert {'--offline', '--no-extensions', '--no-skills', '--no-context-files'} <= {*launch.argv}
    assert (values(launch, '--session-id'), values(launch, '--name')) == (['local.pi'], ['My Pi'])
    assert values(launch, '--session-dir') == [str(launch.session_root)] == [str(kwargs['context'].roots.session_root)]
    assert values(launch, '-e') == [str(pi.PI_TERMINAL_EXTENSION), str(plugin)]
    assert values(launch, '--skill') == [str(skills.resolve())]
    channel, text = values(launch, '--append-system-prompt')
    assert 'harness_read' in channel and text == 'You are here.'
    assert launch.environment['PI_OFFLINE'] == '1'
    assert 'sample-key-private' not in ''.join(launch.argv)


@pytest.mark.parametrize('args,flag', [
    (('--approve',), '--approve'), (('--no-approve',), '--no-approve'), ((), '--no-approve'),
])
@pytest.mark.parametrize('git', [True, False])
def test_the_folder_is_approved_only_on_request_and_both_ways_start(launch_inputs, tmp_path, args, flag, git):
    spec, kwargs = launch_inputs
    if not git:
        kwargs['cwd'] = tmp_path.resolve() / 'plain folder'
        kwargs['cwd'].mkdir()
    launch = prepare_pi_terminal(replace(spec, args=args), **kwargs)
    assert [token for token in launch.argv if token in ('--approve', '--no-approve')] == [flag]
    assert launch.cwd == kwargs['cwd'] and bool(launch.warnings) is (flag == '--no-approve')


@pytest.mark.parametrize('args', [('--approve', '--session=x'), ('--approve', '--extension', 'x'),
                                  ('--approve', '--mode', 'rpc'), ('--approve', '-r')])
def test_options_that_mobe_sets_itself_are_refused(launch_inputs, args):
    spec, kwargs = launch_inputs
    with pytest.raises(ValueError):
        prepare_pi_terminal(replace(spec, args=args), **kwargs)


@pytest.mark.parametrize('provider,model,args,expected', [
    (None, None, (), ([], [])),
    ('other', 'chosen', (), (['other'], ['chosen'])),
    ('other', None, ('--model=chosen',), (['other'], ['chosen'])),
    (None, 'chosen', ('--provider', 'other'), (['other'], ['chosen'])),
    (None, None, ('--model=old', '--provider', 'old', '--model', 'chosen', '--provider=other'), (['other'], ['chosen'])),
])
def test_the_model_is_named_when_it_is_known(launch_inputs, provider, model, args, expected):
    spec, kwargs = launch_inputs
    launch = prepare_pi_terminal(replace(spec, model_provider=provider, model=model, args=('--approve', *args)), **kwargs)
    assert (values(launch, '--provider'), values(launch, '--model')) == expected


@pytest.mark.parametrize('field,option', [('model_provider', '--provider'), ('model', '--model')])
def test_a_model_choice_given_twice_is_refused(launch_inputs, field, option):
    spec, kwargs = launch_inputs
    with pytest.raises(ValueError, match=f'{option} was supplied both'):
        prepare_pi_terminal(replace(spec, **{field: 'same'}, args=('--approve', f'{option}=same')), **kwargs)


@pytest.mark.parametrize('choice', [{'model': 'chosen'}, {'model_provider': 'other'}])
def test_half_a_model_choice_is_refused(launch_inputs, choice):
    spec, kwargs = launch_inputs
    with pytest.raises(ValueError, match='together'):
        prepare_pi_terminal(replace(spec, **choice), **kwargs)


def test_an_unknown_model_of_a_provider_mobe_defines_is_refused_with_the_choices(launch_inputs, monkeypatch):
    from mobe.core.edge.adapters.harness.pi import interface

    spec, kwargs = launch_inputs
    monkeypatch.setattr(interface, 'pi_model_definitions', lambda _environment: {
        'defined': {'baseUrl': 'http://127.0.0.1:1', 'models': [{'id': 'one'}, {'id': 'two'}]}})
    with pytest.raises(ValueError, match='one, two'):
        prepare_pi_terminal(replace(spec, model_provider='defined', model='three'), **kwargs)
    launch = prepare_pi_terminal(replace(spec, model_provider='defined', model='two'), **kwargs)
    assert (values(launch, '--provider'), values(launch, '--model')) == (['defined'], ['two'])
    native = Path(launch.environment['PI_CODING_AGENT_DIR'])
    assert not (native / 'models.json').exists()
    assert not (native / 'settings.json').exists()


@pytest.mark.parametrize('payload', [
    '{',
    '[]',
    '{}',
    json.dumps({'providers': None}),
    json.dumps({'providers': []}),
    json.dumps({'providers': {'deepseek': 'bad'}}),
    json.dumps({'providers': {'deepseek': {'models': None}}}),
    json.dumps({'providers': {'deepseek': {'models': 123}}}),
    json.dumps({'providers': {'deepseek': {'models': 'bad'}}}),
    json.dumps({'providers': {'deepseek': {'models': {'id': 'x'}}}}),
    json.dumps({'providers': {'deepseek': {'models': [123]}}}),
    json.dumps({'providers': {'deepseek': {'models': [{'id': ''}]}}}),
])
def test_a_corrupt_native_models_file_is_refused_without_overwriting_it(launch_inputs, payload):
    from mobe.core.edge.adapters.harness.pi.bindings.errors import PiStartPreconditionError

    spec, kwargs = launch_inputs
    native_models = kwargs['context'].roots.native_root / 'models.json'
    native_models.write_text(payload)
    with pytest.raises(PiStartPreconditionError, match='not a valid model file'):
        prepare_pi_terminal(replace(spec, model_provider='deepseek', model='deepseek-flash'), **kwargs)
    assert native_models.read_text() == payload


def test_native_models_file_merges_with_builtin_choices_without_overwriting(launch_inputs):
    from mobe.core.edge.adapters.harness.pi.bindings.errors import PiStartPreconditionError

    spec, kwargs = launch_inputs
    native_models = kwargs['context'].roots.native_root / 'models.json'
    seeded = json.dumps({'providers': {
        'deepseek': {
            'baseUrl': 'http://127.0.0.1:9999/v1', 'api': 'openai-completions',
            'models': [{'id': 'custom-one'}],
        },
        'anthropic': {
            'baseUrl': 'http://127.0.0.1:9998/v1',
            'models': [{'id': 'custom-claude'}],
        },
    }})
    native_models.write_text(seeded)
    with pytest.raises(PiStartPreconditionError, match='deepseek-flash, custom-one'):
        prepare_pi_terminal(replace(spec, model_provider='deepseek', model='unknown-two'), **kwargs)
    for vendor, model_id in (
        ('deepseek', 'deepseek-flash'),
        ('deepseek', 'custom-one'),
        ('anthropic', 'claude-sonnet'),
        ('anthropic', 'custom-claude'),
    ):
        launch = prepare_pi_terminal(replace(spec, model_provider=vendor, model=model_id), **kwargs)
        assert (values(launch, '--provider'), values(launch, '--model')) == ([vendor], [model_id])
    assert native_models.read_text() == seeded


def test_non_gateway_mobe_openai_base_url_refusal_is_scoped_to_affected_provider(launch_inputs):
    from mobe.core.edge.adapters.harness.pi.bindings.errors import PiStartPreconditionError
    from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
    from mobe.core.runtime.harness.runtime.interactive_env import project_interactive_environment
    from mobe.core.runtime.ports import ModelExecution

    spec, kwargs = launch_inputs
    loopback = 'http://127.0.0.1:3425/v1'
    projected = project_interactive_environment(
        {**kwargs['environment'], 'MOBE_OPENAI_BASE_URL': loopback}, include_runtime=True,
    )
    assert projected['MOBE_OPENAI_BASE_URL'] == loopback
    migration_hint = 'unset MOBE_OPENAI_BASE_URL and configure PI_CODING_AGENT_DIR/models.json natively'
    for affected_vendor in ('deepseek', 'DeepSeek', 'DEEPSEEK'):
        with pytest.raises(PiStartPreconditionError, match=migration_hint):
            prepare_pi_terminal(
                replace(spec, model_provider=affected_vendor, model='deepseek-flash'),
                **{**kwargs, 'environment': projected},
            )
    assert not (kwargs['context'].roots.native_root / 'models.json').exists()
    with pytest.raises(PiStartPreconditionError, match='implicit default selection'):
        prepare_pi_terminal(
            replace(spec, model_provider=None, model=None),
            **{**kwargs, 'environment': projected},
        )
    for empty_args in (
        ('--approve', '--provider', '', '--model', ''),
        ('--approve', '--provider', '', '--model', 'claude-sonnet'),
        ('--approve', '--provider', 'anthropic', '--model', ''),
    ):
        with pytest.raises(PiStartPreconditionError, match='implicit default selection'):
            prepare_pi_terminal(
                replace(spec, model_provider=None, model=None, args=empty_args),
                **{**kwargs, 'environment': projected},
            )
    explicit_unrelated = prepare_pi_terminal(
        replace(spec, model_provider='anthropic', model='claude-sonnet'),
        **{**kwargs, 'environment': projected},
    )
    assert (values(explicit_unrelated, '--provider'), values(explicit_unrelated, '--model')) == (
        ['anthropic'], ['claude-sonnet'],
    )
    assert 'MOBE_OPENAI_BASE_URL' not in explicit_unrelated.environment
    settings = kwargs['context'].roots.projection_root / 'settings.json'
    for projected_vendor in ('deepseek', 'DeepSeek'):
        settings.write_text(json.dumps({'defaultProvider': projected_vendor, 'defaultModel': 'deepseek-flash'}))
        with pytest.raises(PiStartPreconditionError, match=migration_hint):
            prepare_pi_terminal(
                replace(spec, model_provider=None, model=None),
                **{**kwargs, 'environment': projected},
            )
    settings.unlink()
    project_settings = kwargs['context'].roots.workspace_root / '.pi' / 'settings.json'
    project_settings.parent.mkdir(exist_ok=True)
    project_settings.write_text(json.dumps({'defaultProvider': 'anthropic', 'defaultModel': 'claude-sonnet'}))
    with pytest.raises(PiStartPreconditionError, match='implicit default selection'):
        prepare_pi_terminal(
            replace(spec, model_provider=None, model=None, args=('--no-approve',)),
            **{**kwargs, 'environment': projected},
        )
    approved_unrelated = prepare_pi_terminal(
        replace(spec, model_provider=None, model=None, args=('--approve',)),
        **{**kwargs, 'environment': projected},
    )
    assert (values(approved_unrelated, '--provider'), values(approved_unrelated, '--model')) == (
        ['anthropic'], ['claude-sonnet'],
    )
    assert 'MOBE_OPENAI_BASE_URL' not in approved_unrelated.environment
    project_settings.unlink()
    without_url = prepare_pi_terminal(replace(spec, model_provider=None, model=None), **kwargs)
    assert (values(without_url, '--provider'), values(without_url, '--model')) == ([], [])
    bound_spec = replace(spec, args=('--approve',), model='group/work',
                         model_binding={'bindingRef': 'test', 'bindingRevision': 1})
    home = kwargs['context'].roots.agent_home
    gateway_launch = ChildEnvironmentLaunch(
        CompleteChildEnvironment((('MOBE_AGENT_DIR', str(home)),)),
        bound_spec.name,
        model_execution=ModelExecution(bound_spec.model, 'http://127.0.0.1:9876'),
    )
    bound = prepare_pi_terminal(bound_spec, **{**kwargs, 'environment': projected}, gateway_launch=gateway_launch)
    assert (values(bound, '--provider'), values(bound, '--model')) == (['magpie'], ['group/work'])
    assert 'MOBE_OPENAI_BASE_URL' not in bound.environment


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
    assert (values(launch, '--provider'), values(launch, '--model')) == (['magpie'], [spec.model])
    native = Path(launch.environment['PI_CODING_AGENT_DIR'])
    assert native.is_relative_to(home) and native != kwargs['context'].roots.native_root
    assert values(launch, '--session-dir') == [str(launch.session_root)] and launch.session_root.is_relative_to(home)
    config = json.loads((native / 'models.json').read_bytes())['providers']
    assert [*config] == ['magpie'] and len(config['magpie']['models']) == 1
    assert config['magpie']['models'][0]['baseUrl'] == execution.gateway_url
    assert config['magpie']['models'][0]['compat'] == {'sendSessionAffinityHeaders': True}
    settings = json.loads((native / 'settings.json').read_bytes())
    assert settings == {'defaultProvider': 'magpie', 'defaultModel': spec.model}
    with pytest.raises(ValueError, match='requires model execution'):
        prepare_pi_terminal(spec, **kwargs)
    with pytest.raises(ValueError, match='conflict with the logical binding'):
        prepare_pi_terminal(replace(spec, model_provider='other'), **kwargs, gateway_launch=complete)
    bad_endpoint = replace(complete, model_execution=ModelExecution(spec.model, 'https://example.com:9876'))
    with pytest.raises(ValueError, match='loopback gateway'):
        prepare_pi_terminal(spec, **kwargs, gateway_launch=bad_endpoint)
    wrong_model = replace(complete, model_execution=ModelExecution('group/other', 'http://127.0.0.1:9876'))
    with pytest.raises(ValueError, match='differs from the bound model'):
        prepare_pi_terminal(spec, **kwargs, gateway_launch=wrong_model)


def test_terminal_checks_launch_identity(launch_inputs):
    spec, kwargs = launch_inputs
    for invalid in (replace(spec, harness='jev'), replace(spec, harness='claude'),
                    replace(spec, session_ref='other')):
        with pytest.raises(ValueError):
            prepare_pi_terminal(invalid, **kwargs)


def test_a_link_in_place_of_the_agents_own_folder_is_refused(launch_inputs, tmp_path):
    spec, kwargs = launch_inputs
    elsewhere = tmp_path / 'elsewhere'
    kwargs['cwd'].rename(elsewhere)
    kwargs['cwd'].symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError):
        prepare_pi_terminal(spec, **kwargs)
