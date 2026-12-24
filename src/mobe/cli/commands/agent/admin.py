"""``mobe agent`` administration command modules."""

from __future__ import annotations

from typing import Any

import typer
from mobe.cli.commands.common.groups import group

from mobe.cli.commands.common.services import get_services
from mobe.cli.output import CliResult, confirm
from mobe.error import codes
from mobe.cli.output.status import (
    render_agent_list, render_agent_reset, render_agent_row, render_reset_preview,
)


agent_app = group(
    help=(
        "Create, inspect and destroy the agents registered on this machine. "
        "An agent is an identity plus its configuration; the harness it runs "
        "on is a runtime binding, not part of the agent, so the same agent "
        "can be started on claude today and pi tomorrow."
    )
)

secret_app = group(
    help="Manage explicit per-agent secret grants without exposing values."
)

migration_app = group(
    help="Preflight, execute, and roll back one authorized agent-home migration.",
    no_args_is_help=True,
)

home_app = group(
    help="Inspect and migrate the agent home directories on this machine.",
    no_args_is_help=True,
)

config_app = group(
    help="Validate, atomically replace, or roll back an existing P2 config root.",
    no_args_is_help=True,
)

@agent_app.command("list")
def agent_list(
    inactive_since: str | None = typer.Option(
        None,
        "--inactive-since",
        help="Show only agents with no recorded or hinted activity in this duration.",
    ),
    exclude_wf: bool = typer.Option(
        False, "--exclude-wf", help="Exclude wf-* workflow workers."
    ),
    main: bool = typer.Option(
        False,
        "--main",
        help=(
            "Show only this device's 主 Agent (main Agent, mobe by default). "
            "Fails when the daemon has not created it yet; cannot be combined "
            "with --inactive-since or --exclude-wf."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """List local agents, presence and scoped cell run diagnostics.

    Missing runState means unsupported, not idle. Permission coverage=false
    means the carrier cannot report permission waits, not that none exist.
    The 主 Agent row is labelled; --main shows only that row. An agent being
    destroyed shows the status 正在删除 ahead of its run state.
    """
    services = get_services()

    def operation() -> CliResult:
        if main and (inactive_since is not None or exclude_wf):
            raise services.CliError(
                codes.INVALID_ARGUMENT,
                "--main cannot be combined with --inactive-since or --exclude-wf",
            )
        result = services.runtime.request(
            "agent.list",
            {
                **(
                    {"inactiveSince": inactive_since}
                    if inactive_since is not None
                    else {}
                ),
                **({"excludeWf": True} if exclude_wf else {}),
            },
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("agents"), list)
            or not all(isinstance(row, dict) for row in result["agents"])
        ):
            raise services.CliError(
                "INVALID_RESPONSE", "daemon agent.list result must contain agent rows"
            )
        if main:
            result = _only_main_agent(result, services.CliError)
        return CliResult(result, render=render_agent_list)

    services.runtime.execute(operation, json_output=json_output)


def _only_main_agent(result: dict[str, Any], error: Any) -> dict[str, Any]:
    rows = [row for row in result["agents"] if row.get("main") is True]
    if len(rows) == 1:
        return {**result, "agents": rows}
    raise error(
        codes.AGENT_NOT_FOUND,
        "这台设备还没有主 Agent：登录后 daemon 会自动创建，稍后重试 "
        "`mobe agent list --main`；未登录时先运行 `mobe login`",
        {"main": len(rows), "agents": [row.get("actor") for row in result["agents"]]},
    )

@agent_app.command("unblock")
def agent_unblock(
    name: str = typer.Argument(..., help="Blocked agent name."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Release a durable agent block so its next delivery may proceed."""
    services = get_services()

    services.runtime.execute(
        lambda: services.runtime.request("agent.unblock", {"name": name}),
        json_output=json_output,
    )

@agent_app.command("rename")
def agent_rename(
    name: str = typer.Argument(..., help="The agent: name, display name, a.<id> or agent URI."),
    display_name: str = typer.Argument(..., help="The new display name."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Change an agent's display name; its id, address, home and grants stay."""
    services = get_services()

    def operation() -> CliResult:
        result = services.runtime.request(
            "agent.rename", {"name": name, "displayName": display_name}
        )
        if not isinstance(result, dict) or not isinstance(result.get("agent"), dict):
            raise services.CliError(
                "INVALID_RESPONSE", "daemon agent.rename result must contain the agent row"
            )
        return CliResult(result, render=render_agent_row)

    services.runtime.execute(operation, json_output=json_output)

@agent_app.command("destroy")
def agent_destroy(
    name: str = typer.Argument(..., help="Actor name of the agent to destroy."),
    yes: bool = typer.Option(
        False, "--yes", help="Confirm this irreversible deletion."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Permanently delete an agent. THIS CANNOT BE UNDONE.

    Destroying an agent stops its connectors, deletes its record, and discards
    its undelivered messages. There is no tombstone and no revival: messages
    already sent to this agent lose a resolvable recipient, and recreating the
    same name later gives you a new, empty agent -- not this one back. While
    the deletion is in progress the agent is listed with the status 正在删除.
    Interactive terminals may confirm after seeing the workspace inventory;
    non-interactive callers must pass --yes.
    """
    services = get_services()

    def operation() -> Any:
        services = get_services()
        if not yes and (json_output or not services._stdin_isatty()):
            raise services.CliError(
                "CONFIRMATION_REQUIRED",
                f"destroying agent {name!r} from a non-interactive command requires --yes",
            )
        preview = services.runtime.request("agent.destroy.preview", {"name": name})
        operation_id = preview.get("operationId")
        workspace = preview.get("workspace")
        if not isinstance(operation_id, str) or not operation_id or not isinstance(workspace, dict):
            raise services.CliError("INVALID_RESPONSE", "deletion preview must return operationId and workspace")
        files = workspace.get("files")
        size = workspace.get("bytes")
        if type(files) is not int or type(size) is not int or files < 0 or size < 0:
            raise services.CliError("INVALID_RESPONSE", "deletion preview returned an invalid workspace inventory")
        if not yes:
            inventory = "文件数量未知，仍可能删除文件" if workspace.get("unreadableEntries") else f"{files} 个文件、{size} 字节"
            prompt = (
                f"将删除 workspace({inventory})，以及 agent "
                f"{name!r} 的记录、连接器和未送达消息。继续？"
            )
            if not confirm(prompt):
                raise services.CliError("CANCELLED", "agent destroy cancelled")
        return services.runtime.request("agent.destroy", {"operationId": operation_id})

    services.runtime.execute(operation, json_output=json_output)


@agent_app.command("reset")
def agent_reset(
    name: str = typer.Argument(..., help="The agent: name, display name, a.<id> or agent URI."),
    yes: bool = typer.Option(False, "--yes", help="Reset without asking for confirmation."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Reset an agent to no harness, like a fresh 主 Agent.

    Stops the agent, then clears its 默认 harness and any other harness
    choice, models, launch settings, harness args and working directory.
    Its address, name, avatar, memory, conversations, groups and connected
    platforms are kept; afterwards pick a harness again.  This is how the 主 Agent, which cannot
    be destroyed, returns to the unconfigured state.  The daemon shows what
    is cleared and kept before you confirm; non-interactive callers must
    pass --yes.
    """
    services = get_services()

    def operation() -> Any:
        if not yes and (json_output or not services._stdin_isatty()):
            raise services.CliError(
                "CONFIRMATION_REQUIRED",
                f"resetting agent {name!r} from a non-interactive command requires --yes",
            )
        preview = services.runtime.request("agent.reset.preview", {"name": name})
        operation_id = preview.get("operationId") if isinstance(preview, dict) else None
        if (
            not isinstance(operation_id, str)
            or not operation_id
            or not isinstance(preview.get("clears"), list)
            or not isinstance(preview.get("keeps"), list)
        ):
            raise services.CliError(
                "INVALID_RESPONSE", "reset preview must return operationId, clears and keeps"
            )
        if not yes and not confirm(
            f"重置 agent {name!r}？", preview=render_reset_preview(preview)
        ):
            raise services.CliError("CANCELLED", "agent reset cancelled")
        try:
            result = services.runtime.request("agent.reset", {"operationId": operation_id})
        except services.CliError as error:
            if error.code != codes.PREVIEW_STALE:
                raise
            raise services.CliError(
                error.code,
                "预览之后内容有变化，请重新运行命令查看并确认。重置没有完成，Agent 可能已经停止运行。",
                error.data,
            ) from error
        return CliResult(result, render=render_agent_reset)

    services.runtime.execute(operation, json_output=json_output)
