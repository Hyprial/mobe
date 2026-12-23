"""Inspect and change an Agent's listing in joined organizations."""

from collections.abc import Mapping
from typing import Any

import typer

from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.output import CliResult

agent_org_app = group(help="Manage where an Agent is listed.", no_args_is_help=True)


def _render_list(data: Mapping[str, Any]) -> str:
    lines = [
        f"{row['org']} ({row['spaceId']}): {'listed' if row['listed'] else 'unlisted'}"
        for row in data["orgs"]
    ]
    return "\n".join(lines) if lines else "No joined organizations."


def _render_change(data: Mapping[str, Any]) -> str:
    state = "listed" if data["listed"] else "unlisted"
    summary = f"{data['org']}: {state}."
    if not data["changed"]:
        return f"{summary} This setting was already saved."
    return f"{summary} Saved. Other members will see the change after their devices sync."


@agent_org_app.command("ls")
def list_orgs(
    agent: str = typer.Argument(..., help="Agent name or ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show whether the Agent is listed in each joined organization."""
    runtime = get_services().runtime
    runtime.execute(
        lambda: CliResult(runtime.request("agent.org.list", {"name": agent}), render=_render_list),
        json_output=json_output,
    )


@agent_org_app.command("remove")
def remove(
    agent: str = typer.Argument(..., help="Agent name or ID."),
    org: str = typer.Argument(..., help="Organization name or spaceId."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Remove the Agent from an organization's list."""
    runtime = get_services().runtime
    runtime.execute(
        lambda: CliResult(runtime.request("agent.org.remove", {"name": agent, "org": org}), render=_render_change),
        json_output=json_output,
    )


@agent_org_app.command("add")
def add(
    agent: str = typer.Argument(..., help="Agent name or ID."),
    org: str = typer.Argument(..., help="Organization name or spaceId."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Put the Agent back in an organization's list."""
    runtime = get_services().runtime
    runtime.execute(
        lambda: CliResult(runtime.request("agent.org.add", {"name": agent, "org": org}), render=_render_change),
        json_output=json_output,
    )
