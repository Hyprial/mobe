# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Implements TailnetDestroyPort inside core/edge/services/tailnet/lifecycle/
#   departure/destroy.py without adding direct files to lifecycle/.
# - Admitted root authorities send precisely the confirmed tailnet-shutdown
#   request and retain the closed roster (tailnet_closed=True,
#   tailnet_forgotten=False).
# - Inherited SubSpace bindings (owns_network=False) perform zero sidecar RPC
#   and return tailnet_phase="inherited", tailnet_closed=False.
# - Personal bindings (kind="personal") fail closed with zero sidecar RPC
#   because no single device is authorized to destroy the whole account network.
"""Authority-side tailnet shutdown operation."""

from __future__ import annotations

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    Binding,
    DeleteConfirmation,
    DestroyReceipt,
    Op,
)

from ...sidecar import SidecarRpc


def destroy_tailnet(
    *,
    target: Binding,
    confirmation: DeleteConfirmation | None,
    op: Op,
    rpc: SidecarRpc,
) -> DestroyReceipt:
    """Execute confirmed authority-side root shutdown without forgetting locally."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if confirmation is not None and not isinstance(confirmation, DeleteConfirmation):
        raise TypeError(
            f"confirmation must be DeleteConfirmation or None, got {type(confirmation).__name__}"
        )
    if not isinstance(op, Op):
        raise TypeError(f"op must be an Op, got {type(op).__name__}")
    if not isinstance(op.operation_id, str) or not op.operation_id:
        raise ValueError("operation_id must be a non-empty string")

    if target.kind == "personal":
        raise ForwardingSidecarError(
            "A personal device cannot destroy the whole account tailnet.",
            code="ORG_ACTION_NOT_AUTHORIZED",
        )

    if target.kind == "sub" or not target.owns_network:
        return DestroyReceipt(
            target=target,
            operation_id=op.operation_id,
            tailnet_phase="inherited",
            tailnet_closed=False,
            tailnet_forgotten=False,
            result=None,
        )

    if not target.tailnet_id or confirmation is None:
        return DestroyReceipt(
            target=target,
            operation_id=op.operation_id,
            tailnet_phase="absent",
            tailnet_closed=False,
            tailnet_forgotten=False,
            result=None,
        )

    if confirmation.confirmed is not True:
        raise ForwardingSidecarError(
            "Explicit deletion confirmation is required before tailnet shutdown.",
            code="CONFIRMATION_REQUIRED",
        )
    if (
        not isinstance(confirmation.expected_revision, int)
        or isinstance(confirmation.expected_revision, bool)
    ):
        raise ForwardingSidecarError(
            "Invalid expected revision for tailnet shutdown.",
            code="BAD_REQUEST",
        )

    result = rpc.request(
        "tailnet-shutdown",
        {
            "operationId": op.operation_id,
            "tailnetId": target.tailnet_id,
            "expectedRevision": confirmation.expected_revision,
            "confirmed": True,
            "reason": confirmation.reason,
        },
        deadline=op.deadline,
    )
    return DestroyReceipt(
        target=target,
        operation_id=op.operation_id,
        tailnet_phase="shutdown",
        tailnet_closed=True,
        tailnet_forgotten=False,
        result=result,
    )


__all__ = ["destroy_tailnet"]
