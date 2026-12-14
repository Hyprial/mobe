# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Declares immutable departure value types (LeaveReason, LocalReferences,
#   LeaveReceipt, ConfirmedDevices, RevokeRequest, RevokePlan, RevokeReceipt)
#   and the narrow TailnetLeavePort and TailnetRevokePort Protocols under
#   core/runtime/ports/tailnet/departure.py so core/runtime/ports/ stays at
#   its 7-direct-file structural limit.
# - Neither port calls back into OrgFS, Zenoh, or owner cell projections;
#   upper layers pass immutable snapshots down and apply upper-layer writes
#   between prepare_revoke, commit_revoke, and mark_revoke_projected.
# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Adds DestroyPhase, DeleteConfirmation, DestroyReceipt, and the narrow
#   TailnetDestroyPort Protocol for confirmed authority-side root shutdown
#   (retaining the closed roster) and inherited non-owning zero-RPC no-op.
"""Cross-layer immutable departure value types and narrow tailnet Protocols."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .types import Binding, Op, _freeze, _mutable

LeaveReason = Literal["local", "deleted"]
DestroyPhase = Literal["shutdown", "inherited", "absent"]


@dataclass(frozen=True, slots=True)
class LocalReferences:
    """Immutable snapshot of other local tailnet IDs still held by this home."""

    other_tailnet_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        normalized = tuple(
            item
            for item in self.other_tailnet_ids
            if isinstance(item, str) and item
        )
        object.__setattr__(self, "other_tailnet_ids", normalized)


@dataclass(frozen=True, slots=True)
class LeaveReceipt:
    """Immutable outcome of executing the Tailcat stage of local departure."""

    target: Binding
    operation_id: str
    reason: LeaveReason
    tailnet_unchanged: bool
    tailnet_forgotten: bool
    absent: bool = False
    cleared_local_state: bool = False
    result: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "result", _freeze(self.result))


@dataclass(frozen=True, slots=True)
class ConfirmedDevices:
    """Immutable confirmed device selection for direct authority-side revoke."""

    device_ids: tuple[str, ...]
    expected_revision: int
    authority_device_id: str
    target_identity_digests: Mapping[str, str]
    target_key_digests: tuple[str, ...]
    reason: str = "operator-removal"
    confirmed: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_ids", tuple(self.device_ids))
        object.__setattr__(
            self,
            "target_identity_digests",
            _freeze(dict(self.target_identity_digests)),
        )
        object.__setattr__(self, "target_key_digests", tuple(self.target_key_digests))


@dataclass(frozen=True, slots=True)
class RevokeRequest:
    """Immutable caller intent for a journaled member or device revocation."""

    owner: str
    only_device: str | None = None
    selected_device_ids: tuple[str, ...] | None = None
    reason: str = "operator-removal"
    document_confirmed: bool = False
    seat_fence_pending: bool = False
    seat_fence_revision: int | None = None

    def __post_init__(self) -> None:
        if self.selected_device_ids is not None:
            object.__setattr__(
                self, "selected_device_ids", tuple(self.selected_device_ids)
            )


def _public_revoke_dict(
    *,
    target: Binding,
    operation_id: str,
    owner: str,
    phase: str,
    confirmed: bool,
    device_ids: tuple[str, ...],
    expected_revision: int | None,
    authority_device_id: str | None,
    role: str | None,
    reason: str,
    tailnet_unchanged: bool,
    target_identity_digests: Mapping[str, str | None],
    target_key_digests: tuple[str, ...],
    selected_device_ids: tuple[str, ...] | None,
    remaining_device_ids: tuple[str, ...] | None,
    membership_action: str | None,
    revision_refresh: Mapping[str, Any] | None,
    revision_audit: tuple[Mapping[str, Any], ...],
    result: Mapping[str, Any] | None,
    upper_layer_receipt: str | None,
    zenoh_deny: str | None,
    pending_device_ids: tuple[str, ...] | None,
    revision_conflict_proof: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "operationId": operation_id,
        "tailnetId": target.tailnet_id,
        "owner": owner,
        "deviceIds": list(device_ids),
        "expectedRevision": expected_revision,
        "authorityDeviceId": authority_device_id,
        "role": role,
        "phase": phase,
        "reason": reason,
        "confirmed": confirmed,
        "targetIdentityDigests": dict(target_identity_digests),
        "targetKeyDigests": list(target_key_digests),
    }
    if selected_device_ids is not None:
        payload["selectedDeviceIds"] = list(selected_device_ids)
    if membership_action is not None:
        payload["membershipAction"] = membership_action
    if remaining_device_ids is not None:
        payload["remainingDeviceIds"] = list(remaining_device_ids)
    if revision_refresh is not None:
        payload["revisionRefresh"] = _mutable(revision_refresh)
    if revision_audit:
        payload["revisionAudit"] = _mutable(revision_audit)
    if pending_device_ids is not None:
        payload["pendingDeviceIds"] = list(pending_device_ids)
    if revision_conflict_proof is not None:
        payload["revisionConflictProof"] = revision_conflict_proof
    if upper_layer_receipt is not None:
        payload["upperLayerReceipt"] = upper_layer_receipt
    if zenoh_deny is not None:
        payload["zenohDeny"] = zenoh_deny
    if tailnet_unchanged:
        payload["tailnetUnchanged"] = True
    if result is not None:
        payload["result"] = _mutable(result)
    return payload


@dataclass(frozen=True, slots=True)
class RevokePlan:
    """Immutable journal preparation state returned before upper-layer writes."""

    target: Binding
    operation_id: str
    owner: str
    phase: str
    confirmed: bool
    device_ids: tuple[str, ...]
    expected_revision: int | None = None
    authority_device_id: str | None = None
    role: str | None = None
    reason: str = "operator-removal"
    tailnet_unchanged: bool = False
    target_identity_digests: Mapping[str, str | None] = field(default_factory=dict)
    target_key_digests: tuple[str, ...] = ()
    selected_device_ids: tuple[str, ...] | None = None
    remaining_device_ids: tuple[str, ...] | None = None
    membership_action: str | None = None
    revision_refresh: Mapping[str, Any] | None = None
    revision_audit: tuple[Mapping[str, Any], ...] = ()
    result: Mapping[str, Any] | None = None
    pending_projection: bool = False
    needs_upper_write: bool = False
    upper_layer_receipt: str | None = None
    zenoh_deny: str | None = None
    pending_device_ids: tuple[str, ...] | None = None
    revision_conflict_proof: str | None = None
    journal_key: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_ids", tuple(self.device_ids))
        object.__setattr__(
            self, "target_identity_digests", _freeze(dict(self.target_identity_digests))
        )
        object.__setattr__(self, "target_key_digests", tuple(self.target_key_digests))
        if self.selected_device_ids is not None:
            object.__setattr__(
                self, "selected_device_ids", tuple(self.selected_device_ids)
            )
        if self.remaining_device_ids is not None:
            object.__setattr__(
                self, "remaining_device_ids", tuple(self.remaining_device_ids)
            )
        if self.pending_device_ids is not None:
            object.__setattr__(
                self, "pending_device_ids", tuple(self.pending_device_ids)
            )
        object.__setattr__(self, "revision_refresh", _freeze(self.revision_refresh))
        object.__setattr__(self, "revision_audit", _freeze(tuple(self.revision_audit)))
        object.__setattr__(self, "result", _freeze(self.result))

    def to_public_dict(self) -> dict[str, Any]:
        return _public_revoke_dict(
            target=self.target,
            operation_id=self.operation_id,
            owner=self.owner,
            phase=self.phase,
            confirmed=self.confirmed,
            device_ids=self.device_ids,
            expected_revision=self.expected_revision,
            authority_device_id=self.authority_device_id,
            role=self.role,
            reason=self.reason,
            tailnet_unchanged=self.tailnet_unchanged,
            target_identity_digests=self.target_identity_digests,
            target_key_digests=self.target_key_digests,
            selected_device_ids=self.selected_device_ids,
            remaining_device_ids=self.remaining_device_ids,
            membership_action=self.membership_action,
            revision_refresh=self.revision_refresh,
            revision_audit=self.revision_audit,
            result=self.result,
            upper_layer_receipt=self.upper_layer_receipt,
            zenoh_deny=self.zenoh_deny,
            pending_device_ids=self.pending_device_ids,
            revision_conflict_proof=self.revision_conflict_proof,
        )


@dataclass(frozen=True, slots=True)
class RevokeReceipt:
    """Immutable outcome of a direct or journaled authority-side revocation."""

    target: Binding
    operation_id: str
    owner: str
    phase: str
    confirmed: bool
    device_ids: tuple[str, ...]
    expected_revision: int | None = None
    authority_device_id: str | None = None
    role: str | None = None
    reason: str = "operator-removal"
    tailnet_unchanged: bool = False
    target_identity_digests: Mapping[str, str | None] = field(default_factory=dict)
    target_key_digests: tuple[str, ...] = ()
    selected_device_ids: tuple[str, ...] | None = None
    remaining_device_ids: tuple[str, ...] | None = None
    membership_action: str | None = None
    revision_refresh: Mapping[str, Any] | None = None
    revision_audit: tuple[Mapping[str, Any], ...] = ()
    result: Mapping[str, Any] | None = None
    pending_projection: bool = False
    needs_upper_write: bool = False
    upper_layer_receipt: str | None = None
    zenoh_deny: str | None = None
    pending_device_ids: tuple[str, ...] | None = None
    revision_conflict_proof: str | None = None
    journal_key: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_ids", tuple(self.device_ids))
        object.__setattr__(
            self, "target_identity_digests", _freeze(dict(self.target_identity_digests))
        )
        object.__setattr__(self, "target_key_digests", tuple(self.target_key_digests))
        if self.selected_device_ids is not None:
            object.__setattr__(
                self, "selected_device_ids", tuple(self.selected_device_ids)
            )
        if self.remaining_device_ids is not None:
            object.__setattr__(
                self, "remaining_device_ids", tuple(self.remaining_device_ids)
            )
        if self.pending_device_ids is not None:
            object.__setattr__(
                self, "pending_device_ids", tuple(self.pending_device_ids)
            )
        object.__setattr__(self, "revision_refresh", _freeze(self.revision_refresh))
        object.__setattr__(self, "revision_audit", _freeze(tuple(self.revision_audit)))
        object.__setattr__(self, "result", _freeze(self.result))

    def to_public_dict(self) -> dict[str, Any]:
        return _public_revoke_dict(
            target=self.target,
            operation_id=self.operation_id,
            owner=self.owner,
            phase=self.phase,
            confirmed=self.confirmed,
            device_ids=self.device_ids,
            expected_revision=self.expected_revision,
            authority_device_id=self.authority_device_id,
            role=self.role,
            reason=self.reason,
            tailnet_unchanged=self.tailnet_unchanged,
            target_identity_digests=self.target_identity_digests,
            target_key_digests=self.target_key_digests,
            selected_device_ids=self.selected_device_ids,
            remaining_device_ids=self.remaining_device_ids,
            membership_action=self.membership_action,
            revision_refresh=self.revision_refresh,
            revision_audit=self.revision_audit,
            result=self.result,
            upper_layer_receipt=self.upper_layer_receipt,
            zenoh_deny=self.zenoh_deny,
            pending_device_ids=self.pending_device_ids,
            revision_conflict_proof=self.revision_conflict_proof,
        )


class TailnetLeavePort(Protocol):
    """Local device departure, authority pin lookup, and exclusive receipt cleanup."""

    def leave(
        self,
        target: Binding,
        reason: LeaveReason,
        references: LocalReferences,
        op: Op,
        *,
        clear_local_state: bool = True,
    ) -> LeaveReceipt: ...

    def authority_pin(self, target: Binding) -> str | None: ...

    def clear_local_redemption(
        self,
        target: Binding,
        references: LocalReferences,
    ) -> bool: ...


class TailnetRevokePort(Protocol):
    """Authority-side member revocation, journal transitions, and cleanup."""

    def revoke_devices(
        self,
        target: Binding,
        selection: ConfirmedDevices,
        op: Op,
    ) -> RevokeReceipt: ...

    def prepare_revoke(
        self,
        target: Binding,
        request: RevokeRequest,
        *,
        confirmed: bool,
        operation_id: str | None,
        device_ids: tuple[str, ...] | None,
        seat_snapshot: Mapping[str, Mapping[str, Any]] | None,
        local_device: str,
        operator: str,
        track_projection: bool = True,
        require_seat: bool = False,
        deadline: float | None = None,
    ) -> RevokePlan: ...

    def commit_revoke(
        self,
        target: Binding,
        plan: RevokePlan,
        *,
        upper_receipt: Literal["committed", "preserved"],
        local_device: str,
        operator: str,
        seat_snapshot: Mapping[str, Mapping[str, Any]] | None = None,
        deadline: float | None = None,
    ) -> RevokeReceipt: ...

    def mark_revoke_projected(
        self,
        target: Binding,
        receipt: RevokePlan | RevokeReceipt,
        *,
        seat_snapshot: Mapping[str, Mapping[str, Any]],
        local_device: str,
        operator: str,
        deadline: float | None = None,
    ) -> RevokeReceipt: ...

    def pending_self_leaves(self, target: Binding) -> tuple[str, ...]: ...

    def forget_removals(self, target: Binding) -> int: ...


@dataclass(frozen=True, slots=True)
class DeleteConfirmation:
    """Immutable confirmed root-tailnet shutdown binding."""

    expected_revision: int
    authority_device_id: str
    device_ids: tuple[str, ...] = ()
    reason: str = "org-delete"
    confirmed: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_ids", tuple(self.device_ids))


@dataclass(frozen=True, slots=True)
class DestroyReceipt:
    """Immutable outcome of executing the Tailcat stage of network destruction."""

    target: Binding
    operation_id: str
    tailnet_phase: DestroyPhase
    tailnet_closed: bool
    tailnet_forgotten: bool = False
    result: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "result", _freeze(self.result))

    def to_result_dict(self) -> dict[str, Any] | None:
        if self.result is None:
            return None
        return _mutable(self.result)


class TailnetDestroyPort(Protocol):
    """Authority-side root tailnet shutdown without local roster forgetting."""

    def destroy(
        self,
        target: Binding,
        confirmation: DeleteConfirmation | None,
        op: Op,
    ) -> DestroyReceipt: ...


__all__ = [
    "ConfirmedDevices",
    "DeleteConfirmation",
    "DestroyPhase",
    "DestroyReceipt",
    "LeaveReason",
    "LeaveReceipt",
    "LocalReferences",
    "RevokePlan",
    "RevokeReceipt",
    "RevokeRequest",
    "TailnetDestroyPort",
    "TailnetLeavePort",
    "TailnetRevokePort",
]
