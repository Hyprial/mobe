# Decision record (file header; no inline comments by repository rule):
# - While teleport is being rebuilt (#2717) the daemon refuses, and the command
#   refuses whatever the daemon answers.  An upgraded CLI may still talk to a
#   daemon that was not restarted and would really move the agent, so the one
#   request always carries ``dryRun``: that daemon then checks and moves nothing.
#   Only a daemon that is not running is reported as usual.
# - The arguments and options stay, so scripts get the refusal and not a usage
#   error, and the rebuilt command can take them over.
"""``mobe agent teleport``: refused while moving agents is being rebuilt."""

from __future__ import annotations

import typer

from mobe.cli.commands.agent.admin import agent_app
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import DaemonDisconnectedError, DaemonRestoringError, IpcTimeoutError
from mobe.cli.output import CliResult


@agent_app.command("teleport")
def agent_teleport(
    agent: str = typer.Argument(..., help="The local agent to move."),
    to: str = typer.Option(
        ..., "--to", help="Target node id (MOBE_NODE_ID of the other machine)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Refused for now."),
    yes: bool = typer.Option(False, "--yes", help="Refused for now."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Move an agent to another node (temporarily unavailable).

    While this command is being rebuilt it always refuses, with or without
    --dry-run and --yes: it asks nothing and changes nothing.
    The agent stays on this device.
    """
    services = get_services()

    def operation() -> CliResult:
        try:
            services.runtime.request("teleport.run", {"agent": agent, "to": to, "dryRun": True})
        except (services.CliError, DaemonDisconnectedError, DaemonRestoringError, IpcTimeoutError):
            pass
        raise services.CliError(
            "TELEPORT_RUNTIME_UNSUPPORTED",
            "Moving agents to another device is being rebuilt. "
            f"Agent {agent!r} was not changed; it stays on this device.",
        )

    services.runtime.execute(operation, json_output=json_output)
