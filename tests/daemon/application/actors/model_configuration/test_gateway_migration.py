"""Logical launches against pre-existing grants, proxy settings and saved sessions."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.agent_start.preflight import requires_secret
from mobe.core.app.application.actors.resume_support import _ResumeSupportMixin
from mobe.core.app.application.model_binding.admission import pin
from mobe.core.app.application.model_binding.configure.service import gateway_binding
from mobe.core.app.application.model_binding.facts import launch_row
from mobe.core.app.application.netendpoints.endpoints import compose_daemon_worker_launch
from mobe.core.runtime.ports.interface import binding_directory
from mobe.identity import AgentRegistry, AgentSecretStore, SecretResolver, SecretSource
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from .test_coordinator import setup as setup
from .test_gateway import Provider
from tests.support.identity.saved_models import seed_model_service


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
    runtime, _ = gateway_binding(app, {'name': agent.actor}, supports=lambda _harness: True)
    selection = {'harness': 'codex', 'model': 'group/work'}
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
def test_no_granted_key_reaches_a_terminal_and_service_keys_are_named(case, routed, caplog):
    _, agent, home, registry, _, _, _, launch = case
    resolver = SecretResolver(home, registry)
    if routed:
        seed_model_service(home, 'old', field_name='KEY', value='synthetic-model',
                           endpoint='https://model.example/v1', protocol='openai-completions', vendor_id='deepseek')
    else:
        resolver.create_user_provider('old', {'KEY': 'synthetic-model'})
    resolver.create_user_provider('unclassified', {'KEY': 'synthetic-unknown'})
    resolver.create_user_provider('forgejo', {'FORGEJO_TOKEN': 'synthetic-service'})
    for entry, field, env in [('old', 'KEY', 'DEEPSEEK_API_KEY'), ('unclassified', 'KEY', 'CUSTOM_TOKEN'),
                              ('forgejo', 'FORGEJO_TOKEN', 'FORGEJO_TOKEN')]:
        registry.grant_secret(agent.actor, grant_id=entry, source=SecretSource.USER_PROVIDER, entry_id=entry,
                              field_name=field, environment_names=(env,), revision=1)
    result = launch()
    environment = result.environment.for_exec()
    assert 'DEEPSEEK_API_KEY' not in environment
    assert 'CUSTOM_TOKEN' not in environment
    assert 'FORGEJO_TOKEN' not in environment
    assert result.grants == ()
    assert result.withheld_services == ('forgejo', 'unclassified')
    assert 'synthetic-' not in caplog.text + repr(result) + repr(environment)
    for entry in ('old', 'unclassified', 'forgejo'):
        (home / 'secrets/providers' / f'{entry}.json').unlink()
    assert launch().withheld_services == result.withheld_services


@pytest.mark.parametrize('model_key', [False, True])
def test_a_member_with_its_own_sign_in_gets_no_service_key_either(case, model_key):
    _, agent, home, registry, _, _, spec, _ = case
    resolver = SecretResolver(home, registry)
    resolver.create_user_provider('old', {'KEY': 'synthetic-model'})
    entries = [('grant.abc', 'KEY', 'CUSTOM_TOKEN'), ('forgejo', 'FORGEJO_TOKEN', 'FORGEJO_TOKEN')]
    for entry, field, env in entries + [('old', 'KEY', 'DEEPSEEK_API_KEY')] * model_key:
        registry.grant_secret(agent.actor, grant_id=entry, source=SecretSource.USER_PROVIDER, entry_id=entry,
                              field_name=field, environment_names=(env,), revision=1)

    result = compose_daemon_worker_launch(
        registry=registry, mobe_home=home, spec=replace(spec, model_binding=None, model=None, headless=False),
        channel=SimpleNamespace(actor=agent.actor, identity_environment=dict), environ={})

    assert result.withheld_services == ('forgejo', 'grant.abc')
    assert not {'CUSTOM_TOKEN', 'FORGEJO_TOKEN'} & set(result.environment.for_exec())
    assert result.grants == (('old', 1),) * model_key


@pytest.mark.parametrize(('entry', 'field', 'env'), [
    ('zai-coding-cn', 'KEY', 'PRIVATE_TOKEN'),
    ('openai-codex', 'KEY', 'PRIVATE_TOKEN'),
    ('kimi-coding', 'KEY', 'PRIVATE_TOKEN'),
    ('moonshotai', 'KEY', 'PRIVATE_TOKEN'),
    ('private-entry', 'ZAI_CODING_CN_API_KEY', 'PRIVATE_TOKEN'),
    ('private-entry', 'KEY', 'ZAI_CODING_CN_API_KEY'),
    ('private-entry', 'KEY', 'MOONSHOT_API_KEY'),
    ('private-entry', 'KEY', 'KIMI_API_KEY'),
])
def test_private_model_grant_needs_no_stored_value_for_logical_launch(case, entry, field, env):
    app, agent, _, registry, _, _, _, launch = case
    registry.grant_secret(agent.actor, grant_id='model', source=SecretSource.AGENT_PRIVATE, entry_id=entry,
                          field_name=field, environment_names=(env,), revision=1)
    result = launch()
    assert result.grants == ()
    assert env not in result.environment.for_exec()
    assert not requires_secret(app, agent, 'codex', logical=True)
    assert requires_secret(app, agent, 'codex')


def test_every_declared_harness_credential_is_a_model_grant():
    from scripts.build.generate_harness_credentials import OUTPUT, declared_catalog
    from mobe.core.domain.cells.kinds.agent.runtime.secrets import SecretGrant, secret_environment_name_is_allowed

    catalog = declared_catalog()
    assert json.loads(OUTPUT.read_bytes()) == catalog
    fields = set().union(*catalog['harnesses'].values())
    assert {'MISTRAL_API_KEY', 'OPENROUTER_API_KEY', 'CLOUDFLARE_API_KEY'} <= fields
    assert 'cloudflare' not in catalog['services']
    missed = []
    for source in SecretSource:
        owner = ('other', 'owner-incarnation') if source is SecretSource.AGENT_SHARED else (None, None)
        grant = SecretGrant('worker', 'incarnation', 'test', source, 'custom', 'key', (), 1, *owner)
        for field in sorted(fields):
            if replace(grant, field_name=field).logical_launch_purpose() != 'model':
                missed.append((source, 'field', field))
            if (secret_environment_name_is_allowed(field)
                    and replace(grant, environment_names=(field,)).logical_launch_purpose() != 'model'):
                missed.append((source, 'env', field))
        for provider in catalog['services']:
            assert replace(grant, entry_id=provider).logical_launch_purpose() == 'model'
            assert replace(grant, entry_id=provider, field_name=None).logical_launch_purpose() != 'model'
    assert not missed, missed


@pytest.mark.parametrize('entry', ['cloudflare', 'cloudflare-routes', 'openai'])
def test_route_management_token_and_model_key_on_the_same_entry(case, entry):
    app, agent, _, registry, _, _, _, launch = case
    store = AgentSecretStore(registry.home_receipt(agent.actor).path)
    token, key = 'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_API_KEY'
    store.set(service=entry, field=token, value='synthetic-route', actor=agent.actor, via='daemon', at_ms=1)
    for grant_id, field in [('routes', token), ('model', key)]:
        registry.grant_secret(agent.actor, grant_id=grant_id, source=SecretSource.AGENT_PRIVATE, entry_id=entry,
                              field_name=field, environment_names=(field,), revision=1)
    result = launch()
    assert result.grants == () and result.withheld_services == (entry,)
    assert not {token, key} & set(result.environment.for_exec())
    assert not requires_secret(app, agent, 'codex', logical=True)
    assert requires_secret(app, agent, 'codex')


def test_a_private_service_grant_stops_no_start(case):
    app, agent, _, registry, _, _, _, launch = case
    AgentSecretStore(registry.home_receipt(agent.actor).path).set(
        service='typesafe', field='KEY', value='synthetic-service', actor=agent.actor, via='daemon', at_ms=1,
    )
    registry.grant_secret(agent.actor, grant_id='service', source=SecretSource.AGENT_PRIVATE, entry_id='typesafe',
                          field_name='KEY', environment_names=('TYPESAFE_API_KEY',), revision=1)
    result = launch()
    assert result.grants == () and result.withheld_services == ('typesafe',)
    assert 'TYPESAFE_API_KEY' not in result.environment.for_exec()
    assert not requires_secret(app, agent, 'codex', logical=True)
    assert not requires_secret(app, agent, 'codex')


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


def test_pi_same_model_reconfiguration_and_cross_binding_isolation(tmp_path, setup):
    app, agent, *_ = setup
    home = tmp_path / 'pi-home'
    home.mkdir(mode=0o700)
    registry = AgentRegistry(tmp_path / 'pi-state/agents.sqlite3', owner='owner', machine='node', mobe_home=home)
    try:
        registry.create(agent.actor)
        app._agent_registry = registry
        app.owner = agent.owner = 'owner'
        agent.uri = 'member'
        app.model_provider = Provider()
        runtime, _ = gateway_binding(app, {'name': agent.actor}, supports=lambda _harness: True)
        selection = {'harness': 'pi', 'model': 'group/work'}
        runtime.configure_selection('pi-initial', 0, 1, selection)
        first = pin(app, HarnessLaunchSpec('pi', agent.actor, False, cwd=str(tmp_path)))
        saved = replace(first, session_ref='pi-session-1')
        app.desired_state.upsert_harness(saved)
        agent_home = registry.home_receipt(agent.actor).path
        transcript = binding_directory(saved, agent_home) / 'sessions/1_pi-session-1.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({
            'type': 'session', 'version': 3, 'id': 'pi-session-1', 'cwd': str(tmp_path.resolve()),
        }) + '\n')

        runtime.configure_selection('pi-same', 1, runtime.cell.read()[0].revision, selection)
        current = launch_row(app, agent, agent.uri, saved)
        assert current.model_binding['bindingRevision'] == 2
        assert binding_directory(current, agent_home) == binding_directory(saved, agent_home)
        _ResumeSupportMixin._require_resumable_session(app, current, saved.session_ref)

        other_member = replace(current, member='other-member')
        other_model = replace(current, model='group/other')
        assert binding_directory(other_member, agent_home) != binding_directory(current, agent_home)
        assert binding_directory(other_model, agent_home) != binding_directory(current, agent_home)

        runtime.configure_selection('pi-diff', 2, runtime.cell.read()[0].revision, selection | {'model': 'group/other'})
        with pytest.raises(DaemonRequestError, match='MODEL_RESUME_MISMATCH'):
            launch_row(app, agent, agent.uri, saved)
    finally:
        registry.close()
