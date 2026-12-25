# Decision record (re-check before delivery, 2026-12-24):
# - An approval is checked again immediately before it is sent, both right after
#   issuance and on every later attempt, because the switch or the seat can
#   change in between.
# - A non-member is refused once applications are closed. A credential for an
#   existing seat is sent only while that exact seat is still proven and its
#   issuance was not withdrawn; invitation mailboxes follow the same rule.
# - A credential about to expire is not sent. It is issued again under the next
#   attempt number, through every check of a first issuance. That also covers a
#   record left in ``issuing`` whose saved issuance expired.
# - The time is taken again right before sending, so waiting for the seat answer
#   counts. An invitation with less time left than the margin is refused as
#   expired, because a new credential could not live longer.
# - An unanswered seat question defers the delivery. The seat is asked without
#   the mailbox space lock, since the answer may wait on the network.
"""Decide whether an issued approval may still be delivered."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mobe.kernel import ipc_errors

from ..policy import read_accept_requests
from ...authorities import ACCOUNT_RECORDED
from ..ports import RequestMailboxPorts, VerifiedMailboxRequest
from ..store import mailbox_space_lock, read_issuance_state

DEFER = "deferred"
_EXPIRY_MARGIN_MS = 30_000


def expires_too_soon(expires_at_ms: object, now_ms: int) -> bool:
    return type(expires_at_ms) is int and expires_at_ms < now_ms + _EXPIRY_MARGIN_MS


def renewed_attempt(home: Path, space_id: str, record: Mapping[str, Any], now_ms: int) -> int | None:
    """The next attempt number when the credential of this record ran out, else None. Hold the space lock."""

    if record["decision"] not in {"approve", "approved"}:
        return None
    if record["state"] == "issued":
        expiry = record.get("grantExpiresAtMs")
    elif record["state"] == "issuing":
        issuance = read_issuance_state(home, space_id, str(record["operationId"]))
        expiry = None if issuance is None else issuance["expiresAtMs"]
    else:
        return None
    return int(record.get("attempt", 0)) + 1 if expires_too_soon(expiry, now_ms) else None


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


def account_answer(
    ports: RequestMailboxPorts, space_id: str, tailnet_id: str, mailbox_id: str, verified: VerifiedMailboxRequest,
) -> tuple[str, str]:
    """Record the account of a device that is already a member; the refusal code, or "" and the sealed answer."""

    if ports.record_account is None or ports.seal is None or space_id != tailnet_id:
        return "MEMBER_UNKNOWN", ""
    code = ports.record_account(
        tailnet_id=tailnet_id, owner=verified.preferred_username, verified_sub=verified.sub,
        device_public_key=verified.device_public_key,
    )
    if code:
        return code, ""
    try:
        sealed = ports.seal(
            binding={
                "requestId": verified.request_id, "mailboxId": mailbox_id, "org": space_id, "uid": verified.sub,
                "owner": verified.preferred_username, "devicePublicKey": verified.device_public_key,
                "expiresAtMs": verified.exp_ms,
            },
            payload=ACCOUNT_RECORDED,
        )
        return "", str(sealed["ciphertext"])
    except Exception:  # noqa: BLE001
        return "AUTHORITY_UNREACHABLE", ""
