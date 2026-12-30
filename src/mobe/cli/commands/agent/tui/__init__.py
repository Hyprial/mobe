"""Local operator presentation for daemon-owned member terminals."""

import shlex

import typer

from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.runtime.terminal import follow_terminal, operator_tty
from mobe.error import codes


tui_app = group(help="Access a member terminal on this machine.", no_args_is_help=True)


def member_terminal(name, member, *, json_output, started=None, detach=False):
    services = get_services()
    params = {"name": name}
    argv = ["mobe", "agent", "tui", "attach", name]
    if member is not None:
        params["member"] = member
        argv.extend(["--member", member])
    receipt = {**(started or {}), "attachCommand": shlex.join(argv)}
    with operator_tty(json_output or detach) as fd:
        if fd is None and started is not None:
            return receipt
        if services.runtime.worker_session_binding() is not None:
            raise services.CliError(
                codes.CALLER_NOT_AUTHORIZED,
                "Terminal attach requires a local operator.",
            )
        def query(previous):
            target = params if previous is None else {**params, "previousTerminal": previous}
            return services.runtime.request("agent.tui.attach", target, restore_wait=0, tty_fd=fd)

        state = follow_terminal(query, interactive=fd is not None)
        receipt["terminalState"] = state
        if state == "ended":
            receipt["nextSteps"] = ["Use mobe agent start to restart this member."]
        return receipt


@tui_app.command("attach")
def attach(
    name: str = typer.Argument(..., help="Agent name or URI."),
    member: str | None = typer.Option(
        None, "--member", help="Select the harness member."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Report terminal state without opening a viewer."
    ),
):
    """Attach to a running member terminal on this machine."""
    get_services().runtime.execute(
        lambda: member_terminal(name, member, json_output=json_output),
        json_output=json_output,
        ensure_daemon=False,
    )
