"""The start command of a Codex member that runs in one terminal.

Decision record (hc-only, #2465, 2026-12-25):
- Every setting that matters is a start argument. For Codex an argument wins over
  the project's ``.codex/config.toml``, which wins over the agent's own
  ``config.toml``; so what the own file says is repeated as arguments, except
  tables, which may hold keys. The Magpie file is mobe's own and holds none.
- Approval is Codex's own automatic review, written as the three settings that
  ``--approve-for-me`` stands for. Codex 0.144.4 has the settings but not the flag,
  and the flag refuses ``--sandbox``. An approval the user typed is kept.
- mobe's message tools, by name, need no approval: an unattended Codex must reach
  its inbox. A tool in the user's ``disabled_tools`` stays off.
- No ``--no-daemon``: 0.144.4 does not know it, and 0.178.0 and 0.180.0 never use
  Codex's shared background server when a start has a ``-c`` value, as every start
  here has (read in ``tui/src/daemon_startup.rs``).
- mobe trusts only the workspace it made for the agent, and only without a
  ``.codex``. Elsewhere Codex asks, and hc has no state until a person answers;
  ``CodexCommand.trust_question_expected`` forecasts that.
- hc sets the terminal identity by which Codex decides to report its state, so
  the daemon's own TERM values are not passed on.
- Codex tells nobody its session ID, and may write the session file only in the
  first turn. A new file for the same folder is that session. Files of sub-agents,
  whose source is an object, do not count.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS, AgentRuntimeContext, require_agent_workspace
from mobe.kernel import (
    HarnessLaunchSpec, interactive_codex_runtime_args, validate_codex_member_plugins, validate_harness_launch_args,
)
from ..launch import build_codex_launch_inputs
from ..launch.inputs import _config_argv, _option_values, _thread_execution_params, trust_ahead, trust_question_expected
from ..native_env import preflight_member_credential
from .version import old_codex_notice

__all__ = ['interactive_codex_runtime_args', 'codex_session_files', 'new_codex_sessions', 'old_codex_notice',
           'preflight_member_credential', 'prepare_codex_terminals', 'validate_codex_member_plugins']

_TERMINAL_IDENTITY = ('TERM', 'COLORTERM', 'TERM_PROGRAM')


@dataclass(frozen=True, slots=True)
class CodexCommand:
    """The fields of ``AgentCommand`` in the terminal port, and whether Codex will ask about the folder."""

    argv: tuple[str, ...]
    cwd: str
    env: dict[str, str] = field(repr=False)
    trust_question_expected: bool | None = None


def _own_settings(root: Path) -> dict[str, object]:
    """The agent's own settings; Codex itself reports a file it cannot read."""
    try:
        return tomllib.loads((root / 'config.toml').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _trusted(cwd: Path, workspace_root: Path) -> bool:
    try:
        require_agent_workspace(cwd, workspace_root)
    except (OSError, ValueError):
        return False
    return trust_ahead(cwd, permissions='ask', mobe_workspace=True)


def _permission_args(args: tuple[str, ...], own_sandbox: object, full_access: bool) -> tuple[str, ...]:
    chosen = _thread_execution_params(args)
    typed = _option_values(args, '--sandbox', '-s')
    sandbox = (typed[0] if typed else chosen.get('sandbox')
               or ('danger-full-access' if full_access else own_sandbox or 'workspace-write'))
    approval = chosen.get('approvalPolicy')
    reviewer = 'auto_review' if approval is None else 'user'
    return ('--ask-for-approval', str(approval or 'on-request'), '--sandbox', str(sandbox),
            *_config_argv({'approvals_reviewer': reviewer}))


def prepare_codex_terminals(
    spec: HarnessLaunchSpec, *, context: AgentRuntimeContext, command: tuple[str, ...], cwd: Path,
    environment: Mapping[str, str], interactive_channel: Mapping[str, object], session_ref: str | None = None,
    config_args: tuple[str, ...] = (), gateway_launch=None, full_access: bool = False, instructions: str | None = None,
) -> CodexCommand:
    """Build the start command. *instructions* is added to the agent's own developer instructions."""
    if spec.harness != 'codex' or spec.headless or context is None or context.harness != 'codex':
        raise ValueError('Codex terminal requires an interactive Codex runtime context')
    if len(command) != 1 or not command[0] or session_ref == '' or spec.session_ref not in (None, session_ref):
        raise ValueError('Codex terminal needs one executable and a consistent session reference')
    if session_ref and session_ref.startswith('-'):
        raise ValueError('Invalid Codex session reference')
    if (environment.get('HOME') != str(context.roots.tool_home)
            or environment.get('CODEX_HOME') != str(context.roots.native_root)):
        raise ValueError('Codex terminal environment disagrees with managed roots')
    interactive_codex_runtime_args(validate_harness_launch_args('codex', spec.args))
    validate_codex_member_plugins(config_args)
    cwd = Path(cwd).resolve(strict=True)
    trusted = _trusted(cwd, context.roots.workspace_root)
    inputs = build_codex_launch_inputs(
        spec, environment, tool_profile=True, member_terminal=True, interactive_channel=interactive_channel,
        allow_legacy_home_fallback=False, approve_mobe_tools=MOBE_MESSAGE_TOOLS,
        trusted_workspace=cwd if trusted else None)
    env = {name: value for name, value in {**environment, **inputs.environment}.items()
           if name not in (*_TERMINAL_IDENTITY, 'MOBE_WORKER_SESSION_REF')}
    env.update(MOBE_AGENT_SESSION='1', MOBE_WORKER_ACTOR=str(interactive_channel['actor']),
               MOBE_WORKER_SESSION_REF_FILE=str(interactive_channel['session_ref_file']))
    if gateway_launch is not None:
        from ..launch.gateway import gateway_home
        root = gateway_home(spec, gateway_launch)
        env['CODEX_HOME'] = str(root)
        own = _own_settings(root)
    else:
        root = Path(context.roots.native_root)
        own = {key: value for key, value in _own_settings(root).items()
               if key.startswith(('model', 'sandbox_mode', 'developer_instructions')) and isinstance(value, str)}
    permissions = _permission_args(spec.args, own.pop('sandbox_mode', None), full_access)
    flags = {**own, **inputs.expected_session_flags, 'check_for_update_on_startup': False}
    if model := spec.model or _thread_execution_params(spec.args).get('model'):
        flags['model'] = model
    if instructions:
        flags['developer_instructions'] = '\n\n'.join(filter(None, (own.get('developer_instructions'), instructions)))
    resume, target = (('resume',), (session_ref,)) if session_ref else ((), ())
    return CodexCommand((*command, *resume, *config_args, *_config_argv(flags), *permissions,
                         '--no-alt-screen', *target), str(cwd), env,
                        False if trusted else trust_question_expected(cwd, root))


def codex_session_files(root: str) -> list[Path]:
    return sorted((Path(root) / 'sessions').rglob('rollout-*.jsonl'))


def new_codex_sessions(root: str, cwd: str, known: list[str]) -> list[str]:
    """IDs of the sessions for *cwd* whose files are not in *known*; none while one cannot be read yet."""
    found = []
    for path in codex_session_files(root):
        if path.name in known:
            continue
        try:
            with path.open(encoding='utf-8') as file:
                meta = json.loads(file.readline())['payload']
            folder, session, source = meta['cwd'], meta['id'], meta.get('source')
        except (OSError, ValueError, LookupError, TypeError):
            return []
        if not isinstance(source, dict) and os.path.normcase(os.path.realpath(folder)) == os.path.normcase(cwd):
            found.append(session)
    return found
