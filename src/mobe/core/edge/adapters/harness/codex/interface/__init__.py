"""Daemon-facing Codex member launch, adoption and carrier entry points."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from mobe.core.runtime.ports.interface import require_agent_workspace
from mobe.kernel import HarnessLaunchSpec, Logger, interactive_codex_runtime_args, validate_codex_member_plugins, validate_harness_launch_args
from ..app_server import (
    THREAD_START_TIMEOUT_SECONDS_DEFAULT,
    CodexInteractiveResumePending,
    _thread_execution_params,
    full_access_args,
    interactive_channel_config_args,
)
from ..carrier import create_member_carrier
from ..launch import build_codex_launch_inputs
from ..native_env import preflight_member_credential as preflight_member_credential
from ..launch.inputs import _config_argv, parse_session_flags, trust_ahead, trust_question_expected, workspace_trust
from .member import CodexMemberClient, connect_codex_member, generation_socket

if TYPE_CHECKING:
    from mobe.core.runtime.ports.interface import AgentRuntimeContext

__all__ = ['THREAD_START_TIMEOUT_SECONDS_DEFAULT', 'CodexInteractiveResumePending', 'CodexTerminalPair', 'connect_codex_member',
           'create_member_carrier', 'interactive_channel_config_args', 'interactive_codex_runtime_args', 'preflight_member_credential',
           'prepare_codex_terminals', 'validate_codex_member_plugins']


@dataclass(frozen=True, slots=True)
class CodexTerminalPair:
    server_argv: tuple[str, ...]
    tui_argv: tuple[str, ...]
    environment: dict[str, str] = field(repr=False)
    client: CodexMemberClient = field(repr=False)
    trust_question_expected: bool | None = None
    cwd: Path | None = None


def prepare_codex_terminals(
    spec: HarnessLaunchSpec, *, context: AgentRuntimeContext, command: tuple[str, ...], cwd: Path,
    generation_dir: Path, environment: Mapping[str, str], session_ref: str | None = None,
    config_args: tuple[str, ...] = (), interactive_channel: Mapping[str, object] | None = None,
    secret_environment_names: tuple[str, ...] = (), gateway_launch=None, extra_skill_roots: tuple[Path, ...] = (),
    full_access: bool = False, permissions: str | None = None, mobe_workspace: bool = False,
) -> CodexTerminalPair:
    """Build both programs for a private generation. The caller owns the directory and process lifetime."""
    socket = generation_socket(generation_dir)
    if spec.harness != 'codex' or spec.headless or context is None or context.harness != 'codex':
        raise ValueError('Codex pair requires an interactive Codex runtime context')
    if len(command) != 1 or not command[0] or session_ref == '' or spec.session_ref not in (None, session_ref):
        raise ValueError('Codex pair needs one executable and consistent native session reference')
    if session_ref and session_ref.startswith('-'):
        raise ValueError('Invalid native Codex session reference')
    if (environment.get('HOME') != str(context.roots.tool_home)
            or environment.get('CODEX_HOME') != str(context.roots.native_root)):
        raise ValueError('Codex terminal environment disagrees with managed roots')
    if interactive_channel is not None and Path(interactive_channel['session_ref_file']) != generation_dir / 'session-ref':
        raise ValueError('Codex member MCP bridge requires this generation’s session-ref file')
    args = interactive_codex_runtime_args(validate_harness_launch_args('codex', spec.args), permissions=permissions)
    if full_access:
        args = full_access_args(args)
    trust_args: tuple[str, ...] = ()
    if permissions is not None:
        cwd = Path(cwd).resolve(strict=True)
        if mobe_workspace:
            require_agent_workspace(cwd, context.roots.workspace_root)
    ahead = trust_ahead(cwd, permissions=permissions, mobe_workspace=mobe_workspace)
    if ahead:
        trust_args = _config_argv(workspace_trust(cwd))
        if 'sandbox' not in _thread_execution_params(args):
            args = (*args, '--sandbox', 'workspace-write')
    inputs = build_codex_launch_inputs(spec, environment, tool_profile=True, member_terminal=True, interactive_channel=interactive_channel,
                                       allow_legacy_home_fallback=False,
                                       trusted_workspace=cwd if ahead else None,
                                       approve_mobe_tools=permissions is not None
                                       and _thread_execution_params(args).get('approvalPolicy') == 'never')
    plugins = validate_codex_member_plugins(config_args)
    server_config = (*config_args, *inputs.argv)
    model_args = ('--model', spec.model) if spec.model else ()
    policy = {}
    if session_ref:
        execution = _thread_execution_params(args)
        policy = {key: execution[name] for name, key in [('approvalPolicy', 'approval_policy'),
                  ('approvalsReviewer', 'approvals_reviewer'), ('sandbox', 'sandbox_mode')] if name in execution}
        server_config = (*server_config, *_config_argv(policy))
        resume_model = spec.model or execution.get('model')
        tui_args = ('resume', session_ref, *(('--model', resume_model) if resume_model else ()))
    else:
        tui_args = (*model_args, *args)
    env = {**environment, **inputs.environment}
    if interactive_channel is not None:
        env.pop('MOBE_WORKER_SESSION_REF', None)
        env.update(MOBE_AGENT_SESSION='1', MOBE_WORKER_ACTOR=str(interactive_channel['actor']),
                   MOBE_WORKER_SESSION_REF_FILE=str(generation_dir / 'session-ref'))
    if gateway_launch is not None:
        from ..launch.gateway import gateway_home
        root = gateway_home(spec, gateway_launch)
        env['CODEX_HOME'] = str(root)
        options = dict(native_root=root, session_root=root / 'sessions', projection_root=context.roots.projection_root,
                       model_provider='magpie', gateway_execution=gateway_launch.model_execution)
    else:
        root = context.roots.native_root
        options = dict(native_root=root, session_root=context.roots.session_root, projection_root=context.roots.projection_root,
                       shared_credential=context.shared_credential, authority_prepared=context.authority_prepared,
                       model_provider=spec.model_provider)
    logger = None
    if extra_skill_roots and interactive_channel is not None:
        logger = Logger.worker(Path(interactive_channel['state_dir']), runtime='codex', name=spec.name)
    client = CodexMemberClient(
        generation_dir, **options, expected_home=root, cwd=cwd, command=command,
        extra_skill_roots=extra_skill_roots, logger=logger,
        env=env, config_args=server_config, expected_session_flags=parse_session_flags(server_config),
        secret_environment_names=secret_environment_names, plugin_names=plugins, policy=policy,
    )
    endpoint = f'unix://{socket}'
    return CodexTerminalPair((*command, '--no-daemon', 'app-server', *server_config, '--listen', endpoint),
                             (*command, *tui_args, *trust_args, '--no-alt-screen', '-c', 'check_for_update_on_startup=false',
                              '--remote', endpoint), env, client,
                             None if permissions is None else not ahead and trust_question_expected(cwd, root),
                             None if permissions is None else cwd)
