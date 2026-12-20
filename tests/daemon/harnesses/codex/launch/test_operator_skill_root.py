"""Codex receives the main Agent's operator skill through a per-generation extra root."""

from types import SimpleNamespace

import pytest

import mobe.core.edge.adapters.harness.codex.app_server as app_server
from mobe.core.app.plugins import OPERATOR_SKILL_NAME, materialize_codex_skill_root, operator_skill_dir
from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError, _validate_codex_native_load
from mobe.core.edge.adapters.harness.codex.interface import prepare_codex_terminals
from mobe.core.edge.adapters.harness.codex.process import CodexAppServerRpcError
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.codex.native_home.support import _native_responses


def _with_user_skill(tmp_path, path):
    root, cwd, initialize, config, account, skills = _native_responses(tmp_path)
    skills["data"][0]["skills"] = [{"name": OPERATOR_SKILL_NAME, "path": str(path), "scope": "user"}]
    return dict(initialize=initialize, config_read=config, account_read=account, skills_list=skills,
                native_root=root, cwd=cwd, model_provider="openai")


def test_validation_admits_a_user_skill_only_inside_the_planned_extra_root(tmp_path):
    extra = tmp_path / "generation" / "skills"
    inputs = _with_user_skill(tmp_path, extra / OPERATOR_SKILL_NAME / "SKILL.md")
    evidence = _validate_codex_native_load(**inputs, extra_skill_roots=(extra,))
    assert evidence.user_skills == (OPERATOR_SKILL_NAME,)
    with pytest.raises(CodexAgentHomeError, match="escaped resolved CODEX_HOME"):
        _validate_codex_native_load(**inputs)


def test_validation_still_refuses_user_skills_outside_every_admitted_root(tmp_path):
    inputs = _with_user_skill(tmp_path, tmp_path / "elsewhere" / OPERATOR_SKILL_NAME / "SKILL.md")
    with pytest.raises(CodexAgentHomeError, match="escaped resolved CODEX_HOME"):
        _validate_codex_native_load(**inputs, extra_skill_roots=(tmp_path / "generation" / "skills",))


def prepare(root, **options):
    roots = SimpleNamespace(native_root=root / 'native', projection_root=root / 'projection',
                            session_root=root / 'sessions', tool_home=root / 'home')
    for directory in vars(roots).values():
        directory.mkdir(mode=0o700, exist_ok=True)
    context = SimpleNamespace(harness='codex', roots=roots, shared_credential=None,
                              model_provider=None, authority_prepared=False)
    return prepare_codex_terminals(
        HarnessLaunchSpec('codex', 'alice', False), context=context, command=('/bin/codex',), cwd=root,
        generation_dir=root, environment={'CODEX_HOME': str(roots.native_root), 'HOME': str(roots.tool_home)},
        **options,
    )


def _operator_root(tmp_path):
    return (materialize_codex_skill_root((operator_skill_dir(),), tmp_path / 'skills'),)


def test_main_agent_pair_hands_the_operator_root_to_its_client(tmp_path):
    pair = prepare(tmp_path, extra_skill_roots=_operator_root(tmp_path))
    assert pair.client.extra_skill_roots == (tmp_path / 'skills',)


def test_ordinary_pair_has_no_extra_skill_root(tmp_path):
    assert prepare(tmp_path).client.extra_skill_roots == ()


def _record_connected_load(monkeypatch, client, *, refuse_set=False):
    calls, seen = [], {}

    def request(method, params):
        calls.append((method, params))
        if method == 'skills/extraRoots/set' and refuse_set:
            raise CodexAppServerRpcError('Method not found', code=-32601)
        return {}

    def validate(**kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(client, 'request', request)
    monkeypatch.setattr(app_server, '_validate_codex_native_load', validate)
    client._validate_connected_load({})
    return calls, seen


def test_connected_load_sets_extra_roots_before_listing_skills(tmp_path, monkeypatch):
    pair = prepare(tmp_path, extra_skill_roots=_operator_root(tmp_path))
    calls, seen = _record_connected_load(monkeypatch, pair.client)
    methods = [method for method, _ in calls]
    assert methods.index('skills/extraRoots/set') < methods.index('skills/list')
    assert dict(calls)['skills/extraRoots/set'] == {'extraRoots': [str(tmp_path / 'skills')]}
    assert seen['extra_skill_roots'] == (tmp_path / 'skills',)


def test_ordinary_connected_load_never_sets_extra_roots(tmp_path, monkeypatch):
    calls, seen = _record_connected_load(monkeypatch, prepare(tmp_path).client)
    assert 'skills/extraRoots/set' not in [method for method, _ in calls]
    assert seen['extra_skill_roots'] == ()


def test_codex_without_extra_roots_launches_with_a_visible_warning(tmp_path, monkeypatch):
    pair = prepare(tmp_path, extra_skill_roots=_operator_root(tmp_path))
    warnings = []
    monkeypatch.setattr(app_server, '_warn_extra_roots_unsupported', lambda logger, error: warnings.append(str(error)))
    calls, seen = _record_connected_load(monkeypatch, pair.client, refuse_set=True)
    assert warnings == ['Method not found']
    assert seen['extra_skill_roots'] == ()
    assert 'skills/list' in [method for method, _ in calls]
