# Decision record (S9 layer D, 2026-12-08):
# - The CLI front launcher for interactive Claude (`_start_interactive_claude`,
#   its plaintext secret handover and its legacy PTY admission) is deleted; the
#   daemon starts every interactive Claude member in a daemon-managed terminal
#   through `agent.start`. This module keeps only the argument checks that
#   `mobe agent start` runs before it sends that request.
"""Interactive Claude argument checks for ``mobe agent start``."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services
from mobe.error import codes


_CLAUDE_SESSION_IDENTITY_FLAGS = frozenset(
    {"--session-id", "--resume", "--continue", "-c", "--fork-session"}
)


def _reject_claude_session_identity_args(runtime_args: tuple[str, ...]) -> None:
    services = get_services()
    for arg in runtime_args:
        flag = arg.split("=", 1)[0]
        if flag in _CLAUDE_SESSION_IDENTITY_FLAGS:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                f"{flag} changes Claude session identity, which mobe owns; "
                "resume a session with `mobe agent start claude --resume <session-id>`",
            )


def _interactive_claude_plugin_plan():
    from mobe.core.app.plugins import PluginManifestError, claude_plan, load_manifest

    services = get_services()
    try:
        return claude_plan(load_manifest(services._mobe_home()))
    except PluginManifestError as error:
        raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
    except FileNotFoundError as error:
        raise services.CliError(codes.HARNESS_START_FAILED, str(error)) from error
