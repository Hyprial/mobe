"""A main Agent's member launch carries the mobe operator skill; others do not."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.plugins import OPERATOR_SKILL_NAME, operator_skill_dir
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig
from tests.daemon.inbox.authority.full_writer.support import authority as authority


def _start_claude_member(rig, *, is_main):
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
    from tests.daemon.lifecycle.lifecycle.ports.support import _request

    rig.desired.remove_harness('claude', 'worker', 'editor')
    request = _request('fresh', 0, EnsureHarnessCommand('member-start', HarnessLaunchProjection(
        'claude', 'worker', False, member='editor', cwd=rig.spec.cwd, command=rig.spec.command)))
    rig.desired.apply_harness_lifecycle(request)
    connector, launcher = rig.boot()
    connector.app.agents = SimpleNamespace(
        require=lambda _: SimpleNamespace(agent_id='durable-id', is_main=is_main))
    launcher.start(rig.spec)
    argv, _ = rig.host.launches[-1]
    return [Path(argv[index + 1]) for index, arg in enumerate(argv) if arg == '--plugin-dir']


@pytest.mark.parametrize('is_main', [True, False])
def test_claude_member_launch_selects_operator_skill_from_the_main_marker(rig, is_main):
    plugin_dirs = _start_claude_member(rig, is_main=is_main)
    skills = {path.name for plugin in plugin_dirs for path in (plugin / 'skills').glob('*') if path.is_dir()}
    assert 'mobe-agent' in skills
    assert (OPERATOR_SKILL_NAME in skills) is is_main
    if is_main:
        plugin = next(plugin for plugin in plugin_dirs if (plugin / 'skills' / OPERATOR_SKILL_NAME).is_dir())
        copied = plugin / 'skills' / OPERATOR_SKILL_NAME / 'SKILL.md'
        assert copied.read_bytes() == (operator_skill_dir() / 'SKILL.md').read_bytes()


class _Captured(Exception):
    pass


@pytest.mark.parametrize('operator_skill', [True, False])
def test_pi_member_launch_passes_operator_skill_dir(tmp_path, monkeypatch, operator_skill):
    import mobe.core.app.terminals.connector.prepare as prepare

    seen = {}

    def capture(spec, **kwargs):
        seen.update(kwargs)
        raise _Captured

    monkeypatch.setattr(prepare, 'prepare_pi_terminal', capture)
    spec = SimpleNamespace(harness='pi', command=('pi',))
    with pytest.raises(_Captured):
        prepare.prepare_launch(
            spec, key=None, channel=SimpleNamespace(mobe_home=tmp_path), context=None, environment={},
            cwd=tmp_path, session_ref='s', mode='fresh', digest='d', endpoint=tmp_path / 'e', launch_id=None,
            directory=tmp_path / 'generation', operator_skill=operator_skill,
        )
    assert (operator_skill_dir() in seen['skill_dirs']) is operator_skill


def _start_codex_member(rig, monkeypatch, tmp_path, *, is_main, full_access=False):
    from dataclasses import replace

    from mobe.core.edge.adapters.harness.codex import interface
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
    from tests.daemon.lifecycle.lifecycle.ports.support import _request

    seen = {}

    def capture(spec, **kwargs):
        seen.update(kwargs, listed=[sorted(path.name for path in root.iterdir()) for root in kwargs['extra_skill_roots']])
        raise _Captured

    monkeypatch.setattr(interface, 'prepare_codex_terminals', capture)
    spec = replace(rig.spec, harness='codex', command=(str(tmp_path / 'codex'),))
    request = _request('codex-fresh', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
        spec.harness, spec.name, False, member=spec.member, cwd=spec.cwd, command=spec.command)))
    rig.desired.apply_harness_lifecycle(request)
    context = SimpleNamespace(roots=SimpleNamespace(native_root=tmp_path))
    connector, launcher = rig.boot('codex', context)
    make_channel = launcher._worker_channel_factory
    launcher._worker_channel_factory = lambda spec: replace(make_channel(spec), full_access=full_access)
    connector.app.agents = SimpleNamespace(
        require=lambda _: SimpleNamespace(agent_id='durable-id', is_main=is_main))
    with pytest.raises(Exception):
        launcher.start(spec)
    return seen


@pytest.mark.parametrize('full_access', [True, False])
def test_codex_member_launch_passes_the_channel_s_access(rig, monkeypatch, tmp_path, full_access):
    seen = _start_codex_member(rig, monkeypatch, tmp_path, is_main=False, full_access=full_access)
    assert seen['full_access'] is full_access


@pytest.mark.parametrize('is_main', [True, False])
def test_codex_member_launch_hands_operator_root_only_to_the_main_agent(rig, monkeypatch, tmp_path, is_main):
    seen = _start_codex_member(rig, monkeypatch, tmp_path, is_main=is_main)
    roots = seen['extra_skill_roots']
    if is_main:
        assert seen['listed'] == [[OPERATOR_SKILL_NAME]]
        assert roots[0] == seen['generation_dir'] / 'skills'
    else:
        assert roots == ()
