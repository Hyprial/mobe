"""Git and SSH settings on their way from the Agent's profile to its terminal, in the request to the terminal host.

Claude, Pi and Codex go through a real daemon in
``tests/identity/agents/capabilities/test_agent_git_ssh_capability_e2e.py``.  Here are agy, a profile
with its own SSH settings, which no command of mobe can save yet, and an old Agent without a settings folder.
"""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.domain.cells.kinds.agent.runtime.context import tool_profile_environment
from mobe.core.domain.cells.kinds.agent.runtime.tool_profile import AgentToolProfile, SshToolAuthorization
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from tests.daemon.harnesses.interactive.claude_connector.test_agy_production import agy as agy
from tests.daemon.harnesses.interactive.claude_connector.test_production import authority as authority
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig

DAEMON = {
    'SSH_AUTH_SOCK': '/computer/agent.sock', 'GIT_CONFIG_COUNT': '1',
    'GIT_CONFIG_KEY_0': 'url.https://computer.invalid/.insteadOf', 'GIT_CONFIG_VALUE_0': 'https://rewritten.invalid/',
}


def _profile(root: Path, ssh: bool) -> dict[str, str]:
    signer = SshToolAuthorization(auth_sock='/agent/own.sock', identity_file='/agent/key.pub', known_hosts_file='/agent/known_hosts')
    return tool_profile_environment(root, AgentToolProfile(
        profile_id='own-profile', git_author_name='Agent Name', git_author_email='agent@own.invalid', ssh=signer if ssh else None))


def _start(connector, harness, spec, base, profile, agent_dir=None):
    connector.app._agent_runtime_launch_custody = lambda _: nullcontext()
    context = None if profile is None else SimpleNamespace(
        harness=harness, environment=lambda: dict(profile), shared_credential=None)

    def complete(_spec, worker):
        home = {} if agent_dir is None else {'MOBE_AGENT_DIR': str(agent_dir)}
        return ChildEnvironmentLaunch(environment=build_complete_child_environment(
            base={'PATH': '/usr/bin:/bin', **base}, generated={**worker.identity_environment(), **home, **(profile or {})},
        ), actor=worker.actor, runtime_context=context)

    HarnessLauncher(
        interactive_connectors={harness: connector}, child_environment_factory=complete,
        worker_channel_factory=lambda spec: build_worker_channel(
            actor='agent:owner:node:worker', session_ref=spec.session_ref or str(uuid4()),
            mobe_home=connector.app.mobe_home, state_dir=connector.app.state_dir),
        python_delivery_gate=python_worker_delivery_gate).start(spec)


@pytest.mark.parametrize('ssh', [False, True])
def test_agy_gets_everything_of_the_profile_except_the_agent_socket(agy, tmp_path, ssh):
    profile = _profile(tmp_path / 'tools', ssh)
    connector, _ = agy.boot()
    _start(connector, 'agy', agy.member('editor'), {}, profile, agy.agent_home)
    environment = agy.host.launches[0][1]['env']
    wanted = {name: value for name, value in profile.items() if name != 'SSH_AUTH_SOCK'}
    assert {name: environment.get(name) for name in wanted} == wanted
    assert 'SSH_AUTH_SOCK' not in environment
    assert ('GIT_SSH_COMMAND' in environment) is ssh


def test_an_agent_without_a_profile_gets_none_of_these_settings(rig):
    connector, _ = rig.boot()
    _start(connector, 'claude', rig.spec, DAEMON, None)
    environment = rig.host.launches[0][1]['env']
    assert not [name for name in environment if name.startswith(('GIT_', 'SSH_')) or name in (
        'MOBE_TEA_LOGIN', 'MOBE_TOOL_PROFILE_ID')]


@pytest.mark.parametrize('broken', [{'GIT_CONFIG_VALUE_0': ''}, {'GIT_CONFIG_COUNT': '2'}, {'GIT_CONFIG_KEY_0': 'core.hooksPath'}])
def test_an_invalid_rewrite_group_is_left_out_as_a_whole(tmp_path, broken):
    from mobe.core.runtime.harness.runtime.interactive_env import agent_git_environment

    profile = {**_profile(tmp_path / 'tools', True), **broken}
    environment = agent_git_environment(profile)
    assert environment['GIT_AUTHOR_NAME'] == 'Agent Name'
    assert not {'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0'}.intersection(environment)
