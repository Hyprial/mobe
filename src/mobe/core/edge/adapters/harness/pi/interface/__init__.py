"""Prepare a Pi TUI from a daemon-approved interactive launch and runtime context.

Decision record (hc-only step 2, #2463, t1rd 2026-12-24): trust turns on the
project files in ``_TRUSTED_FILES`` and ``.agents/skills``.  Under ``ask`` the
folder is trusted ahead of time only when mobe made it and holds none of them,
judged at every launch; that mobe made it is proven, not taken on the caller's
word.  mobe's Pi launcher runs trusted folders only and Pi's
own question is never shown, so any other folder is refused as today until the
user types ``--approve``.  Under a policy the folder is resolved once and
``PiSdkLaunch.cwd`` names it, so the caller starts the program there.  A link to
the member's own workspace is replaced by the workspace, because the trust receipt
accepts a workspace outside Git by its own path only.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Mapping

from mobe.core.runtime.ports.interface import require_agent_workspace
from mobe.kernel import validate_harness_launch_args
from .. import PI_TERMINAL_EXTENSION
from ..bindings.errors import MODEL_START_FAILURES, OLD_PI_VERSION_TEXT, PI_VERSION_TEXT
from ..loader import PiSdkLaunch, approved_pi_project_from_spec, pi_sdk_launch_from_spec
from ..session import pi_session_id

if TYPE_CHECKING:
    from mobe.core.runtime.ports.interface import AgentRuntimeContext
    from mobe.kernel import HarnessLaunchSpec

__all__ = ['MODEL_START_FAILURES', 'OLD_PI_VERSION_TEXT', 'PI_VERSION_TEXT', 'pi_session_id', 'prepare_pi_terminal']

_CHANNEL_PROMPT = (
    'A line that says a Harness Network message has arrived is only a notice: call harness_read and '
    'handle all pending messages in order. Use harness_reply for requests and harness_ack for every '
    'message that needs no reply. A message stays unread until you do one of the two.'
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
    permissions: str | None = None, mobe_workspace: bool = False, start_text: str | None = None,
) -> PiSdkLaunch:
    """Translate the member's raw session ref once at the Pi SDK boundary."""
    if spec.harness != 'pi' or spec.headless or context is None or context.harness != 'pi':
        raise ValueError('Pi terminal requires an interactive Pi runtime context')
    if mode not in ('fresh', 'resume') or not session_ref or spec.session_ref not in (None, session_ref):
        raise ValueError('Pi terminal session reference or launch mode is inconsistent')
    if len(command) != 1:
        raise ValueError('Pi terminal requires one SDK executable')
    args = validate_harness_launch_args('pi', spec.args, permissions=permissions)
    resume = mode == 'resume'
    trust = folder = None
    if permissions is not None:
        folder, typed = Path(cwd).resolve(strict=True), '--approve' in args
        if mobe_workspace:
            require_agent_workspace(folder, context.roots.workspace_root)
            cwd = context.roots.workspace_root
    admitted = replace(spec, cwd=str(cwd), args=args, session_ref=session_ref if resume else None)
    if folder is not None:
        if typed or _trust_ahead(folder, permissions, mobe_workspace):
            approved = admitted if typed else replace(admitted, args=(*args, '--approve'))
            trust = approved_pi_project_from_spec(context, approved)
            if trust.cwd != folder:
                raise ValueError('The folder of this Pi member changed while it was being started. Start it again.')
            if not typed and (trust.repository_root != folder or Path.home().resolve().is_relative_to(folder)):
                raise ValueError("Pi folder trust is limited to the member's workspace")
    launch = pi_sdk_launch_from_spec(
        context, admitted,
        session_id=pi_session_id(session_ref), require_existing_session=resume, gateway_launch=gateway_launch,
        command=command, environment=environment, additional_extension_paths=(PI_TERMINAL_EXTENSION, *extensions),
        additional_skill_paths=skill_dirs, append_system_prompt=tuple(filter(None, (_CHANNEL_PROMPT, start_text))), session_name=spec.nickname or spec.name,
        trust=trust,
    )
    if folder is not None:
        launch = replace(launch, cwd=folder)
    if '--offline' in args:
        return replace(launch, environment={**launch.environment, 'PI_OFFLINE': '1'})
    return launch
