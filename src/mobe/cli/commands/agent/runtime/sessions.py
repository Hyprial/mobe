# Decision record (S9 layer D, 2026-12-08):
# - The CLI front launchers for interactive pi and codex (`_start_interactive_pi`,
#   `_start_interactive_codex`, their foreground attach roots and registration
#   waits) are deleted; the daemon starts both in daemon-managed terminals
#   through `agent.start`. This module keeps only the argument and plugin
#   checks that `mobe agent start` runs before it sends that request.
"""Interactive pi and codex argument checks for ``mobe agent start``."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services
from mobe.error import codes


_PI_SESSION_IDENTITY_FLAGS = frozenset(
    {
        "--session-id",
        "--session",
        "--fork",
        "--continue",
        "-c",
        "--resume",
        "-r",
        "--mode",
        "--print",
        "-p",
        "--no-session",
    }
)


def _reject_pi_session_identity_args(runtime_args: tuple[str, ...]) -> None:
    services = get_services()
    for arg in runtime_args:
        flag = arg.split("=", 1)[0]
        if flag in _PI_SESSION_IDENTITY_FLAGS:
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                f"{flag} changes pi session identity or mode, which mobe owns "
                "on an attached launch",
            )


def _interactive_pi_plugin_plan():
    from mobe.core.app.plugins import PluginManifestError, load_manifest, pi_plan

    services = get_services()
    try:
        return pi_plan(load_manifest(services._mobe_home()))
    except PluginManifestError as error:
        raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
    except FileNotFoundError as error:
        raise services.CliError(codes.HARNESS_START_FAILED, str(error)) from error


def _interactive_codex_runtime_args(runtime_args: tuple[str, ...]) -> tuple[str, ...]:
    from mobe.kernel import interactive_codex_runtime_args

    try:
        return interactive_codex_runtime_args(runtime_args)
    except ValueError as error:
        raise get_services().CliError(codes.INVALID_ARGUMENT, str(error)) from error


def _interactive_codex_plugin_plan(*, member_terminal: bool = False):
    from mobe.core.app.plugins import codex_plan, load_manifest
    from mobe.kernel import validate_codex_member_plugins

    services = get_services()
    try:
        plan = codex_plan(load_manifest(services._mobe_home()))
        if member_terminal:
            validate_codex_member_plugins(plan.config_args)
        return plan
    except ValueError as error:
        raise services.CliError(codes.INVALID_ARGUMENT, str(error)) from error
