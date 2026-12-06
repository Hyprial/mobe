"""Operator inbox inspection and explicit retry of one ambiguous member delivery."""

from __future__ import annotations

from typing import Any

import typer

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import _local_operator_identity
from mobe.cli.commands.message import message_app
from mobe.error import codes


@message_app.command("inbox")
def message_inbox(
    actor: str | None = typer.Argument(None, help="Local actor name or agent URI; defaults to the local owner."),
    delivery_after: int | None = typer.Option(None, "--delivery-after", min=0, help="Continue from nextDeliveryAfter in the previous member delivery page."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Read pending messages and notices without fetching or acknowledging them.

    The local operator can also inspect this actor's native member delivery attempts.
    """
    services = get_services()

    def operation() -> Any:
        source = actor if actor is not None else _local_operator_identity()
        params: dict[str, Any] = {"from": source, "view": "inbox"}
        worker = services.runtime.worker_session_binding()
        if worker is not None:
            params["sessionRef"] = worker.session_ref
        if delivery_after is not None:
            params["deliveryAfter"] = delivery_after
        return services.runtime.request("message.query", params)

    services.runtime.execute(operation, json_output=json_output)


@message_app.command("retry-member-delivery")
def retry_member_delivery(
    recipient: str = typer.Argument(..., help="Exact local actor URI from message inbox."),
    member: str = typer.Argument(..., help="Original member from the delivery row."),
    delivery_id: str = typer.Argument(..., help="Original deliveryId from that row."),
    expected_attempt: int = typer.Option(..., "--expected-attempt", min=1, help="Attempt number shown for this delivery in message inbox."),
    accept_possible_duplicate: bool = typer.Option(False, "--accept-possible-duplicate", help="Confirm that the member may receive the same delivery twice."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Authorize one retry of an unknown delivery. Native injection may happen twice."""
    services = get_services()

    def operation() -> Any:
        if not accept_possible_duplicate:
            raise services.CliError(codes.INVALID_ARGUMENT, "Native injection may happen twice; pass --accept-possible-duplicate to authorize.")
        if services.runtime.worker_session_binding() is not None:
            raise services.CliError(codes.CALLER_NOT_AUTHORIZED, "Delivery retry requires a local operator.")
        return services.runtime.request("message.member_delivery.retry", {
            "recipient": recipient, "member": member, "deliveryId": delivery_id,
            "expectedAttempt": expected_attempt, "acceptPossibleDuplicate": True,
        }, restore_wait=0)

    services.runtime.execute(operation, json_output=json_output)
