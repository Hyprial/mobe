"""Prepare and manage a confirmed member connection over operator IPC."""

import json
import sys

import typer

from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.output import CliResult
from mobe.error import codes
from mobe.kernel import LIFECYCLE_IPC_MARGIN_SECONDS, LIFECYCLE_OPERATION_DEADLINE_SECONDS, LIFECYCLE_WAIT_MARGIN_SECONDS

connector_app = group(help="Manage an approved host's communication connection.", no_args_is_help=True)
_LIMIT = 16384
_TIMEOUT = 2 * LIFECYCLE_OPERATION_DEADLINE_SECONDS + 3 * LIFECYCLE_WAIT_MARGIN_SECONDS + LIFECYCLE_IPC_MARGIN_SECONDS


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def _stdin():
    services = get_services()
    if sys.stdin.isatty():
        raise services.CliError(codes.INVALID_ARGUMENT, "Pipe one JSON object through standard input.")
    try:
        data = sys.stdin.read(_LIMIT + 1)
        if len(data.encode("utf-8")) <= _LIMIT:
            payload = json.loads(data, object_pairs_hook=_unique)
            if isinstance(payload, dict) and payload:
                return payload
    except (ValueError, OSError, RecursionError):
        pass
    raise services.CliError(codes.INVALID_ARGUMENT, "Expected one non-empty JSON object of at most 16 KiB.")


def _render_offer(row):
    orgs = ", ".join(
        f"{org['org']} ({org['spaceId']})" for org in row["orgs"] if org["listed"]
    ) or "none"
    return "\n".join([
        f"Account {row['account']} on {row['device']}",
        f"Member {row['member']} ({row['agent'] or 'new Agent'})",
        f"Host {row['host']} · {row['fingerprint']}",
        f"Subject {row['subject']} at {row['context']} · authorization {row['authorization']}",
        f"Listed in {orgs}",
        f"Access {', '.join(row['scope'])}",
        f"Prior reminders accepted {row['attempts']['accepted']}, uncertain {row['attempts']['uncertain']}",
        "The active program will stop." if row["stopsMember"] else "No running program to stop.",
        "Stop the previously attached process first." if row["legacy"] else "The host continues to run the Agent.",
        "No changes made. Confirm only in the trusted host. Disconnecting preserves the Agent and inbox.",
    ])


def _render_state(row):
    return f"Connection {row['state']}" + (f" ({row['version']})" if row.get("version") else "")


@connector_app.command("prepare")
def prepare(
    name: str = typer.Argument(..., help="Existing Agent or the new Agent name."),
    operation: str = typer.Option(..., "--operation", help="Unique operation ID for this binding proposal."),
    version: str | None = typer.Option(None, "--binding-version", help="Current binding if replacing one."),
    json_output: bool = typer.Option(False, "--json", help="Include the short-lived host challenge."),
):
    """Check a host proposal from stdin without launching or changing a member."""
    runtime = get_services().runtime

    def run():
        params = {"name": name, "operation": operation, "host": _stdin()}
        if version is not None:
            params["version"] = version
        return CliResult(runtime.request("agent.connector.prepare", params), render=_render_offer)

    runtime.execute(run, json_output=json_output)


@connector_app.command("status")
def status(
    name: str = typer.Argument(..., help="Agent whose connection to inspect."),
    operation: str | None = typer.Option(None, "--operation", help="Look up a previous operation by its ID."),
    json_output: bool = typer.Option(False, "--json", help="Include the local endpoint when available."),
):
    """Read the current binding or a previous operation. This never retries a write."""
    runtime = get_services().runtime
    params = {"name": name}
    if operation is not None:
        params["operation"] = operation
    runtime.execute(lambda: CliResult(runtime.request("agent.connector.status", params), render=_render_state),
                    json_output=json_output)


@connector_app.command("release")
def release(
    name: str = typer.Argument(..., help="Agent whose communication binding to revoke."),
    operation: str = typer.Option(..., "--operation", help="Unique ID for this revocation."),
    version: str = typer.Option(..., "--binding-version", help="Current binding version from connector status."),
    json_output: bool = typer.Option(False, "--json", help="Return the revocation result as JSON."),
):
    """Revoke the selected binding and stop its communication program, retaining the inbox."""
    runtime = get_services().runtime
    params = {"name": name, "version": version, "operation": operation}
    runtime.execute(lambda: CliResult(runtime.request("agent.connector.release", params, timeout=_TIMEOUT),
                                     render=_render_state), json_output=json_output)


def start_program(name, harness, model):
    services = get_services()
    params = {"name": name, "harness": harness, "mode": "interactive"}
    if harness in {"claude", "codex", "pi"} and model and model.strip():
        params["model"] = model
    elif harness != "external" or model is not None:
        raise services.CliError(codes.INVALID_ARGUMENT, "Choose external or a native harness with a saved model.")
    params["connector"] = _stdin()
    result = services.runtime.request("agent.start", params, timeout=_TIMEOUT)
    if not isinstance(result, dict) or result.get("accepted") is not True:
        raise services.CliError(codes.INVALID_RESPONSE, "Check connection status before continuing.")
    return CliResult(result, render=lambda _: "Start accepted. Check agent connector status before use.")
