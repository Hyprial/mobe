# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Implements direct authority-side Tailcat member-revoke over immutable
#   Binding, ConfirmedDevices, and Op inputs inside
#   core/edge/services/tailnet/lifecycle/departure/revoke.py.
# - Inherited non-owning bindings (owns_network=False) and empty device lists
#   return tailnet_unchanged=True with zero sidecar RPC.
"""Direct authority-side tailnet member-revoke operation."""

from __future__ import annotations

from typing import Any

from mobe.core.runtime.ports import (
    Binding,
    ConfirmedDevices,
    Op,
    RevokeReceipt,
)

from ...sidecar import SidecarRpc


def _validate_devices(device_ids: tuple[str, ...]) -> tuple[str, ...]:
    if any(not isinstance(item, str) or not item for item in device_ids):
        raise ValueError("device_ids entries must be non-empty strings")
    return device_ids


def revoke_devices(
    *,
    target: Binding,
    selection: ConfirmedDevices,
    op: Op,
    rpc: SidecarRpc,
) -> RevokeReceipt:
    """Send an explicit confirmed member-revoke on an owned tailnet binding."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if not isinstance(selection, ConfirmedDevices):
        raise TypeError(
            f"selection must be a ConfirmedDevices, got {type(selection).__name__}"
        )
    if not isinstance(op, Op):
        raise TypeError(f"op must be an Op, got {type(op).__name__}")
    if not isinstance(op.operation_id, str) or not op.operation_id:
        raise ValueError("operation_id must be a non-empty string")
    devices = _validate_devices(selection.device_ids)

    if not target.owns_network or not target.tailnet_id or not devices:
        return RevokeReceipt(
            target=target,
            operation_id=op.operation_id,
            owner="",
            phase="complete",
            confirmed=selection.confirmed,
            device_ids=(),
            expected_revision=selection.expected_revision,
            authority_device_id=selection.authority_device_id,
            role=None,
            reason=selection.reason,
            tailnet_unchanged=True,
            target_identity_digests=selection.target_identity_digests,
            target_key_digests=selection.target_key_digests,
            result=None,
        )

    params: dict[str, Any] = {
        "operationId": op.operation_id,
        "tailnetId": target.tailnet_id,
        "deviceIds": list(devices),
        "reason": selection.reason,
        "confirmed": selection.confirmed,
    }
    if selection.expected_revision is not None:
        params["expectedRevision"] = selection.expected_revision

    result = rpc.request("member-revoke", params, deadline=op.deadline)
    return RevokeReceipt(
        target=target,
        operation_id=op.operation_id,
        owner="",
        phase="complete",
        confirmed=selection.confirmed,
        device_ids=devices,
        expected_revision=selection.expected_revision,
        authority_device_id=selection.authority_device_id,
        role="authority",
        reason=selection.reason,
        tailnet_unchanged=False,
        target_identity_digests=selection.target_identity_digests,
        target_key_digests=selection.target_key_digests,
        result=result,
    )


__all__ = ["revoke_devices"]
