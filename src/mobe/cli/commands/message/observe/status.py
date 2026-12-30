"""The ``mobe message status`` delivery-observation command."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

from collections.abc import Mapping
from typing import Any
import typer

from mobe.cli.commands.common.support import _message_claim_params
from mobe.cli.commands.message import message_app
from mobe.cli.output import CliResult, render_generic
from mobe.kernel import parse_agent_uri


def _render_status(data: Mapping[str, Any]) -> str:
    """``fetched`` stays as it is after the Agent has read the message, so the text claims neither."""
    lines = [render_generic(data)]
    for row in data.get("records") or ():
        if row.get("state") == "fetched" and parse_agent_uri(str(row.get("recipient"))) is not None:
            lines.append(f"{row['messageId']}：已存到对方设备；对方 Agent 读了没有，这里还不知道")
    return "\n".join(lines)


@message_app.command("status")
def message_status(
    source: str = typer.Option(..., "--from", help="Local sending actor."),
    message_id: str | None = typer.Option(
        None, "--message-id", help="One message; omit for every recorded outcome."
    ),
    timeout: float | None = typer.Option(
        None, "--timeout", help="Seconds to wait on other holders (default 2)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show the persisted terminal state of messages you sent.

    Every persisted outcome is ``fetched`` (it is in the recipient's inbox;
    this does not mean it was processed) or ``expired`` (the holder TTL
    elapsed).  For a reply into a messaging app, ``fetched`` means that
    the app accepted it.
    Holder response health remains in ``diagnostics`` and never changes that
    terminal outcome.  ``pending`` means a holder still has it and no verdict
    exists yet; ``unknown`` means no reachable holder has a record.
    """
    services = get_services()

    def operation() -> Any:
        services = get_services()
        params = _message_claim_params(source)
        if message_id is not None:
            params["messageId"] = message_id
        if timeout is not None:
            params["timeoutSeconds"] = timeout
        return CliResult(services.runtime.request("message.status", params), render=_render_status)

    services.runtime.execute(operation, json_output=json_output)
