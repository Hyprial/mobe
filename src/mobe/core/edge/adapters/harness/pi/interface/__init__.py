"""Prepare a Pi TUI from a daemon-approved interactive launch and runtime context.

Decision record (hc-only step 2, #2463, t1rd 2026-12-24): trust turns on the
project files in ``_TRUSTED_FILES`` and ``.agents/skills``.  Under ``ask`` the
folder is trusted ahead of time only when mobe made it and holds none of them,
judged at every launch; that mobe made it is proven, not taken on the caller's
word.  mobe's Pi launcher runs trusted folders only and Pi's
own question is never shown, so any other folder is refused as today until the
user types ``--approve``.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Mapping

from mobe.core.runtime.ports.interface import require_agent_workspace
from mobe.kernel import validate_harness_launch_args
from .. import PI_HARNESS_ATTACH_EXTENSION
from ..bindings.errors import MODEL_START_FAILURES
from ..loader import PiSdkLaunch, pi_sdk_launch_from_spec, resolve_approved_pi_project
from ..session import pi_session_id

if TYPE_CHECKING:
    from mobe.core.runtime.ports.interface import AgentRuntimeContext
    from mobe.kernel import HarnessLaunchSpec

__all__ = ['MODEL_START_FAILURES', 'pi_session_id', 'prepare_pi_terminal']

_CHANNEL_PROMPT = (
    'Harness messages arrive as user messages from Harness Network. Read message bodies with '
    'harness_read_body. Use harness_reply for requests and harness_ack when no reply is required.'
)
_TRUSTED_FILES = ('settings.json', 'mcp.json', 'extensions', 'skills', 'prompts', 'themes', 'SYSTEM.md', 'APPEND_SYSTEM.md')


def _trust_ahead(cwd: Path, permissions: str | None, mobe_workspace: bool) -> bool:
    """Whether the policy may trust *cwd*; under ``ask`` only mobe's own folder without project files."""
    if permissions != 'ask':
        return permissions is not None
    gated = (*(cwd / '.pi' / name for name in _TRUSTED_FILES), cwd / '.agents' / 'skills')
    return mobe_workspace and not any(os.path.lexists(path) for path in gated)


def prepare_pi_terminal(
    spec: HarnessLaunchSpec, *, context: AgentRuntimeContext, command: tuple[str, ...],
    cwd: Path, session_ref: str, mode: Literal['fresh', 'resume'], environment: Mapping[str, str],
    extensions: tuple[Path, ...] = (), skill_dirs: tuple[Path, ...] = (), gateway_launch=None,
    permissions: str | None = None, mobe_workspace: bool = False,
) -> PiSdkLaunch:
    """Translate the member's raw session ref once at the Pi SDK boundary."""
    if spec.harness != 'pi' or spec.headless or context is None or context.harness != 'pi':
        raise ValueError('Pi terminal requires an interactive Pi runtime context')
    if mode not in ('fresh', 'resume') or not session_ref or spec.session_ref not in (None, session_ref):
        raise ValueError('Pi terminal session reference or launch mode is inconsistent')
    if len(command) != 1:
        raise ValueError('Pi terminal requires one SDK executable')
    args = validate_harness_launch_args('pi', spec.args, permissions=permissions)
    trust = None
    if permissions is not None and mobe_workspace:
        require_agent_workspace(cwd, context.roots.agent_home)
    if _trust_ahead(cwd, permissions, mobe_workspace) and '--approve' not in args:
        trust = resolve_approved_pi_project(cwd=str(cwd), runtime_args=(*args, '--approve'),
                                            own_workspace=context.roots.workspace_root, command_name=spec.name)
        if trust.repository_root != trust.cwd or Path.home().resolve().is_relative_to(trust.cwd):
            raise ValueError("Pi folder trust is limited to the member's workspace")
    resume = mode == 'resume'
    launch = pi_sdk_launch_from_spec(
        context, replace(spec, cwd=str(cwd), args=args, session_ref=session_ref if resume else None),
        mode='tui', session_id=pi_session_id(session_ref), require_existing_session=resume, gateway_launch=gateway_launch,
        command=command, environment=environment, additional_extension_paths=(PI_HARNESS_ATTACH_EXTENSION, *extensions),
        additional_skill_paths=skill_dirs, append_system_prompt=(_CHANNEL_PROMPT,), session_name=spec.nickname or spec.name,
        trust=trust,
    )
    if '--offline' in args:
        return replace(launch, environment={**launch.environment, 'PI_OFFLINE': '1'})
    return launch
