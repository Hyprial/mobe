"""Logical launches against pre-existing grants, proxy settings and saved sessions."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.resume_support import _ResumeSupportMixin
from mobe.core.app.application.model_binding.admission import pin
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.app.application.model_binding.facts import launch_row
from mobe.core.app.application.netendpoints.endpoints import compose_daemon_worker_launch
from mobe.core.runtime.ports.interface import binding_directory
from mobe.identity import AgentRegistry, SecretResolver, SecretSource
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from .test_coordinator import setup as setup
from .test_gateway import Provider


@pytest.fixture
def case(tmp_path, setup):
    app, agent, *_ = setup
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    registry = AgentRegistry(tmp_path / 'state/agents.sqlite3', owner='owner', machine='node', mobe_home=home)
    registry.create(agent.actor)
    app._agent_registry = registry
    app.owner = agent.owner = 'owner'
    agent.uri = 'member'
    app.model_provider = Provider()
    runtime, _ = gateway_binding(app, {'name': agent.actor}, supports=lambda *_: True)
    selection = {'harness': 'codex', 'mode': 'headless', 'model': 'group/work'}
    runtime.configure_selection('initial', 0, 1, selection)
    spec = pin(app, HarnessLaunchSpec('codex', agent.actor, True, cwd=str(tmp_path)))

    def launch(spec=spec):
        return compose_daemon_worker_launch(
            registry=registry, mobe_home=home, spec=spec, app=app,
            channel=SimpleNamespace(actor=agent.actor, identity_environment=dict),
            environ={'HTTPS_PROXY': 'http://ambient.example:8000', 'NO_PROXY': 'one.test', 'no_proxy': 'two.test'},
        )

    try:
        yield app, agent, home, registry, runtime, selection, spec, launch
    finally:
        registry.close()


@pytest.mark.parametrize('routed', [False, True])
def test_only_explicit_service_grants_reach_logical_worker(case, routed, caplog):
    _, agent, home, registry, _, _, _, launch = case
    resolver = SecretResolver(home, registry)
    if routed:
        resolver.configure_model_service('old', field_name='KEY', value='synthetic-model',
                                         endpoint='https://model.example/v1', protocol='openai-completions', vendor_id='deepseek')
    else:
        resolver.write_user_provider('old', {'KEY': 'synthetic-model'})
    resolver.write_user_provider('unclassified', {'KEY': 'synthetic-unknown'})
    resolver.write_user_provider('forgejo', {'FORGEJO_TOKEN': 'synthetic-service'})
    for entry, field, env in [('old', 'KEY', 'DEEPSEEK_API_KEY'), ('unclassified', 'KEY', 'CUSTOM_TOKEN'),
                              ('forgejo', 'FORGEJO_TOKEN', 'FORGEJO_TOKEN')]:
        registry.grant_secret(agent.actor, grant_id=entry, source=SecretSource.USER_PROVIDER, entry_id=entry,
                              field_name=field, environment_names=(env,), revision=1)
    result = launch()
    environment = result.environment.for_exec()
    assert 'DEEPSEEK_API_KEY' not in environment
    assert 'CUSTOM_TOKEN' not in environment
    assert environment['FORGEJO_TOKEN'] == 'synthetic-service'
    assert result.grants == (('forgejo', 1),)
    assert any(record.levelname == 'WARNING' and 'unclassified' in record.getMessage() for record in caplog.records)
    assert 'synthetic-' not in caplog.text
    for entry in ('old', 'unclassified'):
        (home / 'secrets/providers' / f'{entry}.json').unlink()
    assert launch().grants == result.grants


@pytest.mark.parametrize('section', [{'url': 'http://legacy.example:3128'}, 'invalid'])
def test_bound_worker_ignores_old_worker_proxy(case, section):
    _, _, home, _, _, _, _, launch = case
    (home / 'settings.json').write_text(json.dumps({'workerProxy': section}))
    env = launch().environment.for_exec()
    assert env['HTTPS_PROXY'] == 'http://ambient.example:8000'
    for name in ('NO_PROXY', 'no_proxy'):
        assert set(env[name].split(',')) == {'one.test', 'two.test', '127.0.0.1', 'localhost', '::1'}


def test_daemon_recovers_transcript_after_same_model_reconfiguration(case):
    app, agent, _, registry, runtime, selection, first, launch = case
    saved = replace(first, session_ref='previous-thread')
    app.desired_state.upsert_harness(saved)
    home = registry.home_receipt(agent.actor).path
    transcript = binding_directory(saved, home) / 'sessions/rollout-previous-thread.jsonl'
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{}\n')
    runtime.configure_selection('same', 1, runtime.cell.read()[0].revision, selection)
    from mobe.core.app.application.restore import _RestoreMixin

    app._merge_stored_harness_args = app._classify_activity_restore_specs = tuple
    current, = _RestoreMixin._classify_restore_specs(app, app.desired_state.load().harnesses)
    assert current == launch_row(app, agent, agent.uri, saved)
    assert current.model_binding['bindingRevision'] == 2
    assert binding_directory(current, home) == transcript.parent.parent
    _ResumeSupportMixin._require_resumable_session(app, current, saved.session_ref)
    assert launch(current).model_execution.model_id == saved.model
    with pytest.raises(DaemonRequestError, match='revision-mismatch'):
        launch(saved)
    runtime.configure_selection('different', 2, runtime.cell.read()[0].revision, selection | {'model': 'group/other'})
    with pytest.raises(DaemonRequestError, match='MODEL_RESUME_MISMATCH'):
        launch_row(app, agent, agent.uri, saved)
