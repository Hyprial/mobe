"""Prepare a harness program and its private files for one member launch.

Claude gets the rules it had before plus mobe's message tools by name. A deny rule goes to Claude unchanged, and Claude
lets it win over an allow rule. Its first-run questions are answered before its files are prepared, so that these say
rightly whether Claude will still ask about the folder.

A saved session whose file is missing gives way to a new conversation, for a restore as for a start (#2542); the
connector says so. "Missing" is judged in the very folder this launch uses. A folder that cannot be read, or two files
for one session, refuse the start instead: nobody can tell then. Claude and Codex continue a session from any folder, Pi
only in the folder it was recorded for. agy names its conversations itself, so its own launch code judges them.
"""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from mobe.core.app.plugins import claude_plan, load_manifest, materialize_claude_skill_plugin, pi_plan
from mobe.core.edge.adapters.harness.claude.interface import answer_first_run, prepare_claude_terminal
from mobe.core.edge.adapters.harness.pi.interface import packaged_version, prepare_pi_terminal, require_supported_version
from mobe.core.edge.adapters.provider.magpie.interface import read_tool_version
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS, binding_directory
from mobe.kernel import DaemonRequestError, ipc_errors, secure_private_directory, write_private_file_atomic


class SavedSessionUnusable(RuntimeError):
    """Whether the conversation can be continued is unknown, so neither it nor a new one is started."""

    code = ipc_errors.HARNESS_START_FAILED
    permanent_start_failure = True
    start_precondition_failure = True


def has_saved_session(spec, session_ref, *, context, environment, cwd, bound):
    """Whether the program will find the file of *session_ref*; *bound* is a launch with a Magpie model."""
    from mobe.core.app.lifecycle.primitives import require_resumable_session

    home = Path(environment.get('HOME') or Path.home())
    root = binding_directory(spec, Path(environment['MOBE_AGENT_DIR'])) if bound else None
    where = {}
    if spec.harness == 'claude':
        where['config_home'] = root / 'claude' if root else Path(environment.get('CLAUDE_CONFIG_DIR') or home / '.claude')
    elif spec.harness == 'codex':
        where['config_home'] = root or Path(context.roots.native_root)
    else:
        where['pi_sessions'] = root / 'sessions' if root else Path(context.roots.session_root)
    try:
        require_resumable_session(harness=spec.harness, name=spec.name, cwd=str(cwd), session_ref=session_ref, home=home, **where)
    except DaemonRequestError as refused:
        if refused.data['reason'] == 'not-found':
            return False
        raise SavedSessionUnusable(
            f'The saved conversation cannot be continued, and no new one was started: {refused.__cause__}') from refused
    return True


@dataclass
class PiMemberLaunch:
    argv: tuple[str, ...]
    environment: dict[str, str]
    directory: Path
    cwd: Path
    startup_warnings: tuple[str, ...] = ()

    def cleanup(self):
        shutil.rmtree(self.directory)


def prepare_launch(spec, *, key, channel, context, environment, cwd, session_ref, mode, digest, launch_id, directory,
                   gateway_launch=None, operator_skill=False, start_text=None, log=None):
    manifest = load_manifest(channel.mobe_home)
    if spec.harness == 'pi':
        plan = pi_plan(manifest, operator_skill=operator_skill)
        command = spec.command or spec.resolved_command(('pi',))
        launch = prepare_pi_terminal(
            spec, context=context, command=command, cwd=cwd, session_ref=session_ref,
            environment=environment, extensions=plan.extensions, skill_dirs=plan.skill_dirs, gateway_launch=gateway_launch,
            start_text=start_text,
        )
        program = Path(launch.argv[0])
        version = packaged_version(program) or read_tool_version(
            str(program), {**environment, **launch.environment})
        if version is not None:
            require_supported_version(program, version)
        elif log is not None:
            log('warn', 'daemon', 'member.terminal.pi_version_unknown', member=key.member, program=str(program))
        secure_private_directory(directory.parent, create=True)
        directory.mkdir(mode=0o700)
        try:
            write_private_file_atomic(directory / 'session-ref', session_ref.encode(), exclusive=True)
            env = {name: value for name, value in launch.environment.items()
                   if name in ('HOME', 'PATH', 'PI_CODING_AGENT_DIR', 'PI_OFFLINE')}
            env.update(channel.pi_environment(), MOBE_WORKER_SESSION_REF=session_ref, MOBE_PI_TERMINAL='1')
            return PiMemberLaunch(launch.argv, env, directory, launch.cwd, launch.warnings)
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
        answer_first_run(gateway_environment, cwd)
    allowed = tuple(dict.fromkeys((*channel.allowed_tools, *(f'mcp__mobe__{name}' for name in MOBE_MESSAGE_TOOLS))))
    config_dir = {**environment, **gateway_environment}.get('CLAUDE_CONFIG_DIR')
    agent_home = environment.get('MOBE_AGENT_DIR') if context is None else context.roots.agent_home
    prepared = prepare_claude_terminal(
        spec, agent_id=key.agent_id, actor=channel.actor, member=key.member,
        session_ref=session_ref, mode=mode, config_digest=digest,
        executable=Path(executable), cwd=cwd, mcp_module='mobe.core.edge.api.mcp.entry',
        mobe_home=channel.mobe_home, state_dir=channel.state_dir,
        launch_id=launch_id, allowed_tools=allowed, disallowed_tools=channel.disallowed_tools,
        plugin_dirs=plugins, plugin_mcp_configs=configs, permissions='auto', start_text=start_text,
        config_dir=Path(config_dir) if config_dir else None, agent_home=Path(agent_home) if agent_home else None,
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
