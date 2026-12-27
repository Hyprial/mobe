"""A main Agent's member launch carries the mobe operator skill; others do not."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.plugins import OPERATOR_SKILL_NAME, operator_skill_dir
from tests.daemon.harnesses.interactive.claude_connector.test_codex_production import codex_rig as codex_rig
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
    agent = SimpleNamespace(
        agent_id='durable-id', actor='worker', uri='agent:owner:node:worker', is_main=is_main, capabilities={}
    )
    connector.app.agents = SimpleNamespace(require=lambda _: agent, get=lambda _: agent)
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
            cwd=tmp_path, session_ref='s', mode='fresh', digest='d', launch_id=None,
            directory=tmp_path / 'generation', operator_skill=operator_skill,
        )
    assert (operator_skill_dir() in seen['skill_dirs']) is operator_skill


@pytest.mark.parametrize('is_main', [True, False])
def test_codex_member_launch_gives_the_operator_skill_only_to_the_main_agent(codex_rig, is_main):
    member = codex_rig(is_main=is_main, full_access=is_main)
    skills = Path(member.launch['env']['HOME']) / '.agents' / 'skills'
    assert [path.name for path in skills.glob('*')] == ([OPERATOR_SKILL_NAME] if is_main else [])
    argv = member.argv
    assert ('danger-full-access' in argv) is is_main and ('workspace-write' in argv) is not is_main
