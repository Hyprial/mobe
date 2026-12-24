# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Centralizes recipient-side invite redemption, persisted receipt resume,
#   optional member-announce, and bounded-backoff degraded redemption retry
#   under core/edge/services/tailnet/lifecycle/join.py with zero upward calls
#   or callbacks.
# - Root and inherited sub-space bindings both bootstrap target.tailnet_id
#   (the root network) while preserving target in JoinReceipt so sub-space
#   joins never collapse to a no-op.
# - Preserves the existing on-disk receipt path, stable redeem-<inviteId>
#   operation identity, authority pin mismatch / explicit repin rules, store-
#   loss guard, shared deadline budgeting, permanent stale-code refusal, and
#   degraded retry backoff semantics from forwarding/membership/migration.py.
# - Address notice (#2699): a new invitation of the same managing device at another
#   address continues a join. An initialized network keeps its recorded address; a join
#   that never finished takes the address of the new invitation. See same_authority.
"""Recipient-side tailnet join, receipt resume, and degraded retry."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
import math
from pathlib import Path
import time
from typing import Any
import uuid

from ..maintenance import (
    durable_json_write,
    pin_authority,
    same_authority,
    tailnet_settings,
)
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    AllLocal,
    Binding,
    JoinEntry,
    JoinReceipt,
    MembershipSnapshot,
    Op,
    RedeemInvite,
    ResumeReceipt,
    TailnetRow,
)
from mobe.kernel import address_notice_enabled, ipc_errors

from ..receipts import (
    clear_degraded_redemption,
    hold_stale_redemptions,
    initialize_once,
    read_degraded_redemption,
    read_receipt,
    read_receipts,
    receipt_path,
    record_degraded_redemption,
    stale_redemption_code,
    stale_redemption_error,
)
from ..sidecar import NetworkIdentity, SidecarRpc


def _mutable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _mutable(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_mutable(item) for item in value]
    return value


def _valid_trimmed_id(value: object, maximum: int) -> bool:
    if not isinstance(value, str) or not value or value.strip() != value:
        return False
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return 0 < size <= maximum


def _validate_budget(value: float | None, label: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a non-negative finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{label} must be non-negative")
    return numeric


def _check_remaining(leg: str, budget: float, elapsed: float = 0.0) -> float:
    remaining = budget - elapsed
    if remaining <= 0:
        raise ForwardingSidecarError(
            f"Tailnet join leg {leg} exhausted the {budget:g}s join budget.",
            code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            details={"operation": "join", "leg": leg, "budgetSeconds": budget},
        )
    return remaining


def _remaining_budget(
    *,
    leg: str,
    started: float,
    now_fn: Callable[[], float],
    total_deadline: float | None,
    extra_bound: float | None = None,
) -> float | None:
    bound: float | None = None
    if total_deadline is not None:
        bound = _check_remaining(leg, total_deadline, now_fn() - started)
    if extra_bound is not None:
        _check_remaining(leg, extra_bound)
        bound = extra_bound if bound is None else min(bound, extra_bound)
    return bound


def _require_status_row(
    *,
    tailnet_id: str,
    status_reader: Callable[..., MembershipSnapshot],
    remaining_fn: Callable[[str], float | None],
) -> TailnetRow | None:
    snapshot = status_reader(AllLocal(), deadline=remaining_fn("membership-status"))
    if snapshot.source == "unavailable":
        raise ForwardingSidecarError(
            "Tailnet sidecar unavailable.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    return snapshot.tailnet(tailnet_id)


def _run_redemption(
    *,
    home: Path,
    tailnet_id: str,
    params: dict[str, Any],
    initialized: bool,
    rpc: SidecarRpc,
    remaining_fn: Callable[[str], float | None],
) -> tuple[str | None, int | None]:
    result: dict[str, Any] = {}

    def _call(name: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = rpc.request(name, payload, deadline=remaining_fn(name))
        if isinstance(response, Mapping):
            result.update(response)
        return response

    initialize_once(home, params, _call, initialized=initialized)
    clear_degraded_redemption(home, tailnet_id=tailnet_id)
    device_id = (
        result["deviceId"] if isinstance(result.get("deviceId"), str) else None
    )
    raw_rev = result.get("revision")
    revision = (
        raw_rev
        if isinstance(raw_rev, int) and not isinstance(raw_rev, bool)
        else None
    )
    return device_id, revision


def _redeem_entry(
    *,
    home: Path,
    target: Binding,
    entry: RedeemInvite,
    rpc: SidecarRpc,
    status_reader: Callable[..., MembershipSnapshot],
    remaining_fn: Callable[[str], float | None],
) -> tuple[str, str, bool, bool, str | None, int | None]:
    invite_dict = _mutable(entry.invite)
    if not isinstance(invite_dict, dict):
        raise ForwardingSidecarError("Invite must be a mapping.", code="BAD_REQUEST")
    invite_tailnet = invite_dict.get("tailnetId")
    invite_id = invite_dict.get("inviteId")
    authority = invite_dict.get("authority")
    if not isinstance(invite_tailnet, str) or not invite_tailnet:
        raise ForwardingSidecarError("Invite is missing tailnetId.", code="BAD_REQUEST")
    if invite_tailnet != target.tailnet_id:
        raise ForwardingSidecarError(
            "Invite tailnetId does not match resolved target.",
            code="BAD_REQUEST",
        )
    if not isinstance(invite_id, str) or not invite_id:
        raise ForwardingSidecarError("Invite is missing inviteId.", code="BAD_REQUEST")
    try:
        if len(invite_id.encode("utf-8")) > 128:
            raise ForwardingSidecarError(
                "Invite inviteId exceeds maximum length.", code="BAD_REQUEST"
            )
    except UnicodeEncodeError as error:
        raise ForwardingSidecarError(
            "Invite inviteId is not valid UTF-8.", code="BAD_REQUEST"
        ) from error
    if not isinstance(authority, dict):
        raise ForwardingSidecarError("Invite is missing authority.", code="BAD_REQUEST")

    existing_row = _require_status_row(
        tailnet_id=target.tailnet_id,
        status_reader=status_reader,
        remaining_fn=remaining_fn,
    )
    initialized = existing_row is not None
    previous = read_receipt(home, target.tailnet_id)
    if previous is not None and previous.get("state") == "complete" and not initialized:
        raise ForwardingSidecarError(
            "Restore the missing membership store before rejoining.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )

    previous_redemption = (
        previous.get("redemption") if isinstance(previous, Mapping) else None
    )
    previous_invite = (
        previous_redemption.get("invite")
        if isinstance(previous_redemption, Mapping)
        else None
    )
    previous_invite_id = (
        previous_invite.get("inviteId")
        if isinstance(previous_invite, Mapping)
        else None
    )
    new_invite = previous is None or previous_invite_id != invite_id

    recorded = authority
    if (
        previous is not None
        and previous.get("params", {}).get("authority") != authority
    ):
        known = previous.get("params", {}).get("authority")
        explicit_repin = (
            previous.get("state") == "complete"
            and new_invite
            and tailnet_settings(home)["authorities"].get(target.tailnet_id)
            == authority
        )
        if not explicit_repin and not same_authority(known, authority):
            raise ForwardingSidecarError(
                "Explicit re-pin required.", code="AUTHORITY_PIN_MISMATCH"
            )
        if not explicit_repin and initialized:
            recorded = known

    if not new_invite and previous_invite != invite_dict:
        raise ForwardingSidecarError(
            "Persisted redemption receipt conflicts with invite payload.",
            code="OPERATION_CONFLICT",
        )

    params = {"tailnetId": target.tailnet_id, "authority": recorded}
    path = receipt_path(home, target.tailnet_id)
    if new_invite:
        redemption_op_id = "redeem-" + invite_id
        pin_authority(
            home, target.tailnet_id, recorded, replace=not initialized
        )
        durable_json_write(
            path,
            {
                "state": "pending",
                "params": params,
                "redemption": {
                    "operationId": redemption_op_id,
                    "invite": invite_dict,
                },
                "diagnostics": {"source": "invite-v3"},
            },
        )
        clear_degraded_redemption(home, tailnet_id=target.tailnet_id)
    else:
        assert isinstance(previous_redemption, Mapping)
        redemption_op_id = str(previous_redemption["operationId"])

    already_complete = (
        not new_invite
        and previous is not None
        and previous.get("state") == "complete"
    )
    device_id, revision = _run_redemption(
        home=home,
        tailnet_id=target.tailnet_id,
        params=params,
        initialized=initialized,
        rpc=rpc,
        remaining_fn=remaining_fn,
    )
    if revision is None and already_complete and existing_row is not None:
        revision = existing_row.revision
    return (
        redemption_op_id,
        invite_id,
        not already_complete,
        already_complete,
        device_id,
        revision,
    )


def _resume_entry(
    *,
    home: Path,
    target: Binding,
    entry: ResumeReceipt,
    rpc: SidecarRpc,
    status_reader: Callable[..., MembershipSnapshot],
    remaining_fn: Callable[[str], float | None],
) -> tuple[str, str, bool, bool, str | None, int | None]:
    if entry.expected_stage not in ("any", "pending", "complete"):
        raise ValueError(f"unsupported expected_stage: {entry.expected_stage!r}")
    receipt = read_receipt(home, target.tailnet_id)
    if receipt is None:
        raise ForwardingSidecarError(
            "No join receipt found for tailnet.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    state = receipt.get("state")
    if state == "skipped":
        raise ForwardingSidecarError(
            "Join receipt was skipped.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    redemption = receipt.get("redemption")
    if not isinstance(redemption, Mapping):
        if state == "pending":
            raise ForwardingSidecarError(
                "Pending receipt is not an invite redemption.",
                code="OPERATION_CONFLICT",
            )
        raise ForwardingSidecarError(
            "No invite redemption receipt found for tailnet.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    stored_op_id = redemption.get("operationId")
    stored_invite = redemption.get("invite")
    stored_invite_id = (
        stored_invite.get("inviteId")
        if isinstance(stored_invite, Mapping)
        else None
    )
    if (
        not isinstance(stored_op_id, str)
        or not stored_op_id
        or not isinstance(stored_invite_id, str)
        or not stored_invite_id
    ):
        raise ForwardingSidecarError(
            "Malformed persisted redemption receipt.",
            code="BAD_REQUEST",
        )
    if entry.invite_id is not None and entry.invite_id != stored_invite_id:
        raise ForwardingSidecarError(
            "Resume receipt inviteId does not match persisted receipt.",
            code="OPERATION_CONFLICT",
        )
    if entry.operation_id is not None and entry.operation_id != stored_op_id:
        raise ForwardingSidecarError(
            "Resume receipt operationId does not match persisted receipt.",
            code="OPERATION_CONFLICT",
        )
    if entry.expected_stage == "pending" and state != "pending":
        raise ForwardingSidecarError(
            "Resume receipt expected pending stage.",
            code="OPERATION_CONFLICT",
        )
    if entry.expected_stage == "complete" and state != "complete":
        raise ForwardingSidecarError(
            "Resume receipt expected complete stage.",
            code="OPERATION_CONFLICT",
        )
    stale_code = stale_redemption_code(receipt)
    if stale_code is not None:
        raise ForwardingSidecarError(
            stale_redemption_error(stale_code),
            code=stale_code,
            cause="remote-error",
        )

    existing_row = _require_status_row(
        tailnet_id=target.tailnet_id,
        status_reader=status_reader,
        remaining_fn=remaining_fn,
    )
    initialized = existing_row is not None

    if state == "complete":
        if not initialized:
            raise ForwardingSidecarError(
                "Membership store is missing after completed migration; restore its backup.",
                code="MEMBERSHIP_NOT_INITIALIZED",
            )
        return (
            stored_op_id,
            stored_invite_id,
            False,
            True,
            None,
            existing_row.revision if existing_row is not None else None,
        )

    device_id, revision = _run_redemption(
        home=home,
        tailnet_id=target.tailnet_id,
        params=receipt["params"],
        initialized=initialized,
        rpc=rpc,
        remaining_fn=remaining_fn,
    )
    return (
        stored_op_id,
        stored_invite_id,
        True,
        False,
        device_id,
        revision,
    )


def confirm_invitation(
    home: Path, target: Binding, invite: Mapping[str, Any], digest: str, proof: str,
    op: Op, rpc: SidecarRpc,
) -> JoinReceipt:
    if target.tailnet_id != invite.get("tailnetId") or not proof:
        raise ForwardingSidecarError("Invalid invitation.", code="INVITE_INVALID")
    previous = read_receipt(home, target.tailnet_id)
    authority = _mutable(invite["authority"])
    known = previous.get("params", {}).get("authority") if previous else None
    complete = previous is not None and previous.get("state") == "complete"
    superseded = (
        address_notice_enabled() and previous is not None and "redemption" in previous
        and previous.get("state") == "pending"
    )
    if previous is not None and not (
        (complete or superseded) and same_authority(known, authority)
    ):
        raise ForwardingSidecarError("Invitation cannot replace a pending join.", code="INVITE_INVALID")
    result = rpc.request(
        "invite-confirm-v1",
        {"invite": _mutable(invite), "inviteDigest": digest, "proof": proof, "operationId": op.operation_id},
        deadline=op.deadline,
    )
    if (
        result.get("tailnetId") != target.tailnet_id or not same_authority(authority, result.get("authority"))
        or not result.get("deviceId") or type(result.get("revision")) is not int
    ):
        raise ForwardingSidecarError("Missing confirmation receipt.", code="INVALID_STATUS")
    pin_authority(home, target.tailnet_id, authority, replace=not complete)
    if not complete:
        durable_json_write(receipt_path(home, target.tailnet_id), {
            "state": "complete",
            "params": {"tailnetId": target.tailnet_id, "authority": authority},
            "diagnostics": {"source": "invite-confirm-v1"},
        })
    if superseded:
        clear_degraded_redemption(home, tailnet_id=target.tailnet_id)
    return JoinReceipt(
        target, op.operation_id, invite["inviteId"], True,
        device_id=result["deviceId"], revision=result["revision"],
    )


def join_tailnet(
    *,
    home: Path,
    target: Binding,
    entry: JoinEntry,
    op: Op,
    keys: NetworkIdentity,
    rpc: SidecarRpc,
    status_reader: Callable[..., MembershipSnapshot],
    clock: Callable[[], float] | None = None,
) -> JoinReceipt:
    """Redeem an invite or resume a persisted redemption receipt on ``target``."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if not isinstance(entry, (RedeemInvite, ResumeReceipt)):
        raise TypeError(
            f"entry must be RedeemInvite or ResumeReceipt, got {type(entry).__name__}"
        )
    if not isinstance(op, Op):
        raise TypeError(f"op must be an Op, got {type(op).__name__}")
    if (
        not isinstance(op.operation_id, str)
        or not op.operation_id
        or op.operation_id.strip() != op.operation_id
    ):
        raise ValueError("op.operation_id must be a non-empty trimmed string")
    if not _valid_trimmed_id(target.tailnet_id, 1024) or not _valid_trimmed_id(
        target.local_scope_id, 1024
    ):
        raise ForwardingSidecarError(
            "Invalid join target binding.", code="BAD_REQUEST"
        )

    total_deadline = _validate_budget(op.deadline, "deadline")
    announce_extra = _validate_budget(entry.announce_deadline, "announce_deadline")
    now_fn = time.monotonic if clock is None else clock
    started = now_fn()

    def _remaining(leg: str, extra_bound: float | None = None) -> float | None:
        return _remaining_budget(
            leg=leg,
            started=started,
            now_fn=now_fn,
            total_deadline=total_deadline,
            extra_bound=extra_bound,
        )

    handler = _redeem_entry if isinstance(entry, RedeemInvite) else _resume_entry
    operation_id, invite_id, redeemed, already_redeemed, device_id, revision = handler(
        home=home,
        target=target,
        entry=entry,
        rpc=rpc,
        status_reader=status_reader,
        remaining_fn=_remaining,
    )

    receipt = JoinReceipt(
        target=target,
        operation_id=operation_id,
        invite_id=invite_id,
        redeemed=redeemed,
        already_redeemed=already_redeemed,
        announced=False,
        device_id=device_id,
        revision=revision,
    )
    if not entry.announce:
        return receipt
    return announce_join(
        receipt, address=entry.address, deadline=_remaining("member-announce", announce_extra),
        keys=keys, rpc=rpc,
    )


def announce_join(
    receipt: JoinReceipt, *, address: str | None, deadline: float | None,
    keys: NetworkIdentity, rpc: SidecarRpc,
) -> JoinReceipt:
    """Complete the fresh join after the caller has committed local consumption."""
    if receipt.announced or not (receipt.redeemed or receipt.already_redeemed):
        raise ForwardingSidecarError("Expected completed redemption.", code="BAD_REQUEST")
    deadline = _validate_budget(deadline, "deadline")
    if deadline is not None:
        _check_remaining("member-announce", deadline)
    if address is None:
        address = keys.read_own_address()
    if not address:
        raise ForwardingSidecarError("Local address not ready.", code="AUTHORITY_UNREACHABLE")
    result = rpc.request(
        "member-announce",
        {
            "operationId": "announce-" + uuid.uuid4().hex,
            "tailnetId": receipt.target.tailnet_id,
            "address": address,
            "clientPublicByServer": {},
        },
        deadline=deadline,
    )
    revision = result.get("revision") if isinstance(result, Mapping) else None
    return replace(receipt, announced=True, revision=revision if type(revision) is int else receipt.revision)


def retry_degraded_redemption(
    *,
    home: Path,
    rpc: SidecarRpc,
    deadline: float | None = None,
    now_ms: int | None = None,
    log: Callable[..., None] | None = None,
) -> bool:
    """Retry one due degraded redemption receipt with bounded backoff."""
    record = read_degraded_redemption(home)
    if record is None or record.get("retryable") is False:
        return False
    current_ms = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    if current_ms < (record.get("nextAttemptAtMs") or 0):
        return False
    if not rpc.available():
        return False
    tailnet_id = record["tailnetId"]
    receipt = read_receipt(home, tailnet_id)
    if (
        receipt is None
        or receipt.get("state") == "complete"
        or "redemption" not in receipt
    ):
        clear_degraded_redemption(home)
        hold_stale_redemptions(home, read_receipts(home), log)
        return False
    stale_code = stale_redemption_code(receipt)
    if stale_code is not None:
        hold_stale_redemptions(home, {tailnet_id: receipt}, log)
        return False
    started_ms = current_ms
    try:
        initialize_once(
            home,
            receipt["params"],
            lambda op_name, params: rpc.request(op_name, params, deadline=deadline),
            initialized=False,
        )
    except ForwardingSidecarError as error:
        updated = record_degraded_redemption(
            home,
            tailnet_id=tailnet_id,
            invite_id=record.get("inviteId"),
            code=error.code,
            error=str(error),
        )
        if log is not None:
            log(
                "warn",
                "zenoh",
                "membership.redemption.retry-failed",
                tailnetId=tailnet_id,
                code=error.code,
                error=str(error)[:300],
                attempts=updated["attempts"],
                nextRetryAtMs=updated["nextAttemptAtMs"],
                retryable=updated["retryable"],
            )
        return False
    except Exception as error:
        updated = record_degraded_redemption(
            home,
            tailnet_id=tailnet_id,
            invite_id=record.get("inviteId"),
            code=type(error).__name__,
            error=str(error),
        )
        if log is not None:
            log(
                "warn",
                "zenoh",
                "membership.redemption.retry-failed",
                tailnetId=tailnet_id,
                errorType=type(error).__name__,
                error=str(error)[:300],
                attempts=updated["attempts"],
                nextRetryAtMs=updated["nextAttemptAtMs"],
            )
        return False
    previous = clear_degraded_redemption(home)
    elapsed_ms = (
        (time.time_ns() // 1_000_000) - started_ms if now_ms is None else 0
    )
    if log is not None:
        log(
            "info",
            "zenoh",
            "membership.redemption.completed",
            tailnetId=tailnet_id,
            attempts=previous["attempts"] if previous else None,
            elapsedMs=elapsed_ms,
        )
    hold_stale_redemptions(home, read_receipts(home), log)
    return True


__all__ = ["join_tailnet", "retry_degraded_redemption"]
