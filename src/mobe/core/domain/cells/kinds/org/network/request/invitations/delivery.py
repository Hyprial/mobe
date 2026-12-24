# Decision record (re-check before delivery, 2026-12-24):
# - An approval is checked again immediately before it is sent, both right after
#   issuance and on every later attempt, because the switch or the seat can
#   change in between.
# - A non-member is refused once applications are closed. A credential for an
#   existing seat is sent only while that exact seat is still proven and its
#   issuance was not withdrawn; invitation mailboxes follow the same rule.
# - An unanswered seat question defers the delivery. The seat is asked without
#   the mailbox space lock, since the answer may wait on the network.
"""Decide whether an issued approval may still be delivered."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mobe.kernel import ipc_errors

from ..policy import read_accept_requests
from ..ports import RequestMailboxPorts
from ..store import mailbox_space_lock, read_issuance_state

DEFER = "deferred"


def delivery_refusal(
    record: Mapping[str, Any], *, home: Path, fs: Any, space_id: str, tailnet_id: str,
    invitation_only: bool, ports: RequestMailboxPorts, log: Callable[..., None],
) -> str | None:
    """None to send, ``DEFER`` to try later, or the code to refuse the request with."""

    if record["decision"] not in {"approve", "approved"}:
        return None
    operation_id = str(record.get("operationId", ""))
    with mailbox_space_lock(home, space_id):
        issuance = read_issuance_state(home, space_id, operation_id) if operation_id else None
    saved_seat = None if issuance is None else issuance.get("seatVersion")
    if saved_seat is None and not record.get("existingMember"):
        if not invitation_only and not read_accept_requests(fs, space_id):
            return ipc_errors.ORG_REQUESTS_CLOSED
        return None
    if issuance is not None and issuance.get("seatWithdrawal"):
        return "OPERATION_CONFLICT"
    if ports.seat_version is None:
        return None
    try:
        code, seat = ports.seat_version(
            space_id=space_id, tailnet_id=tailnet_id, owner=str(record.get("preferredUsername", "")),
            verified_sub=str(record.get("sub", "")),
        )
    except Exception:  # noqa: BLE001
        log("warn", "org", "org.request.seat_check_failed", spaceId=space_id)
        return DEFER
    if code == "AUTHORITY_UNREACHABLE":
        return DEFER
    if code:
        return code
    if seat is None:
        return "MEMBER_REVOKED"
    return None if seat == saved_seat else "OPERATION_CONFLICT"
