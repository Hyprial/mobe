# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Implements TailnetLeavePort (leave, authority_pin, clear_local_redemption)
#   inside core/edge/services/tailnet/lifecycle/departure/ without upward
#   callbacks to OrgFS or Zenoh.
# - Inherited SubSpace bindings (owns_network=False) or any remaining local
#   reference in LocalReferences produce zero sidecar RPC and zero local state
#   cleanup.  Only an explicit sidecar MEMBERSHIP_NOT_INITIALIZED reply during
#   tailnet-forget is treated as absent=True; an unwired/unavailable RPC seam
#   or any other error (such as LAST_AUTHORITY_REFUSED or timeout) propagates
#   unchanged without clearing local receipts.
"""Tailcat-side local departure, authority pin lookup, and receipt cleanup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.core.edge.services.forwarding.membership.settings import tailnet_settings
from mobe.core.runtime.ports import (
    Binding,
    LeaveReason,
    LeaveReceipt,
    LocalReferences,
    Op,
    TailnetError,
)
from mobe.kernel import fsync_directory

from ...receipts import clear_degraded_redemption, receipt_path
from ...sidecar.rpc import SidecarRpc, SidecarUnavailableError


def _clear_redemption_files(home: Path, tailnet_id: str) -> None:
    path = receipt_path(home, tailnet_id)
    if path.exists():
        path.unlink()
        fsync_directory(path.parent)
    clear_degraded_redemption(home, tailnet_id=tailnet_id)


def authority_pin(*, home: Path, target: Binding) -> str | None:
    """Read the pinned authority deviceId for ``target.tailnet_id`` from settings."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if not target.tailnet_id:
        return None
    pin = tailnet_settings(home)["authorities"].get(target.tailnet_id)
    if isinstance(pin, dict) and isinstance(pin.get("deviceId"), str):
        return pin["deviceId"]
    return None


def clear_local_redemption(
    *,
    home: Path,
    target: Binding,
    references: LocalReferences,
) -> bool:
    """Clear exclusive local migration receipt and degraded redemption state."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if not isinstance(references, LocalReferences):
        raise TypeError(
            f"references must be a LocalReferences, got {type(references).__name__}"
        )
    if not target.tailnet_id or target.tailnet_id in references.other_tailnet_ids:
        return False
    _clear_redemption_files(home, target.tailnet_id)
    return True


def leave_tailnet(
    *,
    home: Path,
    target: Binding,
    reason: LeaveReason,
    references: LocalReferences,
    op: Op,
    rpc: SidecarRpc,
    clear_local_state: bool = True,
) -> LeaveReceipt:
    """Execute the Tailcat-side forget and optional exclusive local cleanup."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if not isinstance(references, LocalReferences):
        raise TypeError(
            f"references must be a LocalReferences, got {type(references).__name__}"
        )
    if not isinstance(op, Op):
        raise TypeError(f"op must be an Op, got {type(op).__name__}")
    if not isinstance(op.operation_id, str) or not op.operation_id:
        raise ValueError("operation_id must be a non-empty string")
    if reason not in ("local", "deleted"):
        raise ValueError(f"unsupported leave reason: {reason!r}")

    if (
        not target.owns_network
        or not target.tailnet_id
        or target.tailnet_id in references.other_tailnet_ids
    ):
        return LeaveReceipt(
            target=target,
            operation_id=op.operation_id,
            reason=reason,
            tailnet_unchanged=True,
            tailnet_forgotten=False,
            absent=False,
            cleared_local_state=False,
            result=None,
        )

    params: dict[str, Any] = {
        "operationId": op.operation_id,
        "tailnetId": target.tailnet_id,
    }
    if reason == "local":
        params["left"] = True
    else:
        params["orgDeleted"] = True

    absent = False
    try:
        result: dict[str, Any] = rpc.request(
            "tailnet-forget",
            params,
            deadline=op.deadline,
        )
    except SidecarUnavailableError:
        raise
    except TailnetError as error:
        if error.code != "MEMBERSHIP_NOT_INITIALIZED":
            raise
        absent = True
        result = {
            "tailnetId": target.tailnet_id,
            "forgotten": True,
            "absent": True,
        }

    cleared = False
    if clear_local_state:
        _clear_redemption_files(home, target.tailnet_id)
        cleared = True

    return LeaveReceipt(
        target=target,
        operation_id=op.operation_id,
        reason=reason,
        tailnet_unchanged=False,
        tailnet_forgotten=True,
        absent=absent,
        cleared_local_state=cleared,
        result=result,
    )


__all__ = [
    "authority_pin",
    "clear_local_redemption",
    "leave_tailnet",
]
