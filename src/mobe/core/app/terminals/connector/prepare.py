"""Prepare a harness program and its private files for one member launch."""

import hashlib
import json
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from mobe import __version__
from mobe.core.app.plugins import claude_plan, load_manifest, materialize_claude_skill_plugin, pi_plan
from mobe.core.edge.adapters.harness.claude.interface import prepare_claude_terminal
from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from mobe.kernel import CHANNEL_PROTOCOL_VERSION, secure_private_directory, write_private_file_atomic


@dataclass
class PiMemberLaunch:
    argv: tuple[str, ...]
    environment: dict[str, str]
    directory: Path

    def cleanup(self):
        shutil.rmtree(self.directory)


def prepare_launch(spec, *, key, channel, context, environment, cwd, session_ref, mode, digest, endpoint, launch_id, directory,
                   gateway_launch=None, operator_skill=False, start_text=None):
    manifest = load_manifest(channel.mobe_home)
    if spec.harness == 'pi':
        plan = pi_plan(manifest, operator_skill=operator_skill)
        command = spec.command or spec.resolved_command(('pi',))
        launch = prepare_pi_terminal(
            spec, context=context, command=command, cwd=cwd, session_ref=session_ref, mode=mode,
            environment=environment, extensions=plan.extensions, skill_dirs=plan.skill_dirs, gateway_launch=gateway_launch,
        )
        secure_private_directory(directory.parent, create=True)
        directory.mkdir(mode=0o700)
        try:
            token = secrets.token_hex(32)
            config = directory / 'carrier.json'
            write_private_file_atomic(directory / 'member-report.sha256', hashlib.sha256(token.encode('ascii')).digest(), exclusive=True)
            write_private_file_atomic(directory / 'session-ref', session_ref.encode(), exclusive=True)
            payload = dict(member=key.member, relay=str(endpoint), reportToken=token,
                           channelBuildVersion=__version__, channelProtocolVersion=CHANNEL_PROTOCOL_VERSION)
            write_private_file_atomic(config, json.dumps(payload).encode(), exclusive=True)
            env = {name: launch.environment[name] for name in ('HOME', 'PI_CODING_AGENT_DIR', 'PI_OFFLINE') if name in launch.environment}
            env.update(channel.pi_environment(), MOBE_WORKER_SESSION_REF=session_ref, MOBE_PI_MEMBER_CONFIG=str(config))
            return PiMemberLaunch(launch.argv, env, directory)
        except BaseException:
            shutil.rmtree(directory)
            raise
    if spec.harness == 'agy':
        from .agy import prepare_agy_member

        return prepare_agy_member(spec, member=key.member, channel=channel, context=context, environment=environment,
                                  cwd=cwd, session_ref=session_ref, directory=directory, start_text=start_text)
    if spec.harness != 'claude':
        raise ValueError('Unsupported interactive member harness')
    command = spec.command or ()
    if len(command) > 1:
        raise ValueError('A Claude member terminal requires a pinned executable without command arguments')
    executable = command[0] if command else environment.get('MOBE_CLAUDE_EXECUTABLE')
    executable = executable or spec.resolved_command(('claude',))[0]
    plan = claude_plan(manifest, operator_skill=operator_skill)
    if any(server.get('env') for server in plan.mcp_servers.values()):
        raise ValueError('Interactive plugin MCP configuration cannot carry environment values')
    skills = directory / 'skills-plugin'
    plugins = (skills, *plan.plugin_dirs) if plan.skill_dirs else plan.plugin_dirs
    configs = (directory / 'plugins.json',) if plan.mcp_servers else ()
    gateway_environment = {}
    if gateway_launch is not None:
        from mobe.core.edge.adapters.harness.claude.interface import gateway_environment as project_gateway
        base, model_env = project_gateway(spec, gateway_launch, environment)
        gateway_environment = {**base, **model_env}
    prepared = prepare_claude_terminal(
        spec, agent_id=key.agent_id, actor=channel.actor, member=key.member,
        session_ref=session_ref, mode=mode, config_digest=digest, carrier_endpoint=endpoint,
        executable=Path(executable), cwd=cwd, mcp_module='mobe.core.edge.api.mcp.entry',
        turn_pulse_module='mobe.core.app.turn_pulse', mobe_home=channel.mobe_home, state_dir=channel.state_dir,
        launch_id=launch_id, allowed_tools=channel.allowed_tools, disallowed_tools=channel.disallowed_tools,
        plugin_dirs=plugins, plugin_mcp_configs=configs,
    )
    try:
        if plan.skill_dirs:
            materialize_claude_skill_plugin(plan.skill_dirs, skills)
        if configs:
            write_private_file_atomic(configs[0], json.dumps({'mcpServers': plan.mcp_servers}).encode(), exclusive=True)
        if gateway_environment:
            from dataclasses import replace
            prepared = replace(prepared, environment={**gateway_environment, **prepared.environment})
        return prepared
    except BaseException:
        prepared.cleanup()
        raise
