# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Centralizes authority-side invite-create under core/edge/services/tailnet/
#   so org.invite and org.request approval paths share one typed port without
#   duplicating wire validation or sidecar RPC plumbing.
# - Root and inherited sub-space bindings both select target.tailnet_id as the
#   network and target.local_scope_id as the target spaceId.
# - Device-bound grants require all three existing fields (boundOwner,
#   boundSubject, boundClientPublic) together or none, keeping the returned v3
#   invitation envelope unchanged.
"""Authority-side tailnet invitation issuance over stable operationId."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.services.forwarding.policy import (
    CANONICAL_NODEKEY,
    ZERO_NODEKEY,
    ForwardingSidecarError,
)
from mobe.core.runtime.ports import (
    Binding,
    InviteGrant,
    InviteReceipt,
    Op,
)

from ..sidecar import SidecarRpc

_MAX_SAFE_INT = (1 << 53) - 1


def _valid_utf8(value: object, maximum: int, *, trimmed: bool = False) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if trimmed and value.strip() != value:
        return False
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return 0 < size <= maximum


def _valid_bare_uid(value: object) -> bool:
    return isinstance(value, str) and _valid_utf8(value, 1024) and not value.startswith("user:")


def _valid_nodekey(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(CANONICAL_NODEKEY.fullmatch(value))
        and value != ZERO_NODEKEY
    )


def _valid_positive_int(value: object) -> bool:
    return type(value) is int and 0 < value <= _MAX_SAFE_INT


def _validate_invite_response(
    raw: Any,
    *,
    target: Binding,
    grant: InviteGrant,
    is_bound: bool,
) -> dict[str, Any]:
    raw_invite = raw.get("invite") if isinstance(raw, Mapping) else None
    if not isinstance(raw_invite, Mapping):
        raise ForwardingSidecarError(
            "Malformed invite-create response.", code="BAD_REQUEST"
        )
    invite = dict(raw_invite)
    if (
        type(invite.get("version")) is not int
        or invite.get("version") != 3
        or not isinstance(invite.get("inviteId"), str)
        or not invite["inviteId"]
        or not isinstance(invite.get("token"), str)
        or not invite["token"]
        or not _valid_positive_int(invite.get("expiresAtMs"))
        or not isinstance(invite.get("authority"), Mapping)
        or not invite["authority"]
    ):
        raise ForwardingSidecarError(
            "Malformed invite-create response.", code="BAD_REQUEST"
        )
    if invite.get("tailnetId") != target.tailnet_id:
        raise ForwardingSidecarError(
            "Invite response tailnetId mismatch.", code="INVITE_INVALID"
        )
    if "spaceId" in invite and invite["spaceId"] != grant.space_id:
        raise ForwardingSidecarError(
            "Invite response spaceId mismatch.", code="INVITE_INVALID"
        )
    if is_bound:
        for field_name, expected in (
            ("boundOwner", grant.bound_owner),
            ("boundSubject", grant.bound_subject),
            ("boundClientPublic", grant.bound_client_public),
        ):
            actual = invite.get(field_name)
            if actual is not None and actual != expected:
                raise ForwardingSidecarError(
                    f"Invite response {field_name} mismatch.",
                    code="OPERATION_CONFLICT",
                )
    return invite


def invite_tailnet(
    *,
    target: Binding,
    grant: InviteGrant,
    op: Op,
    rpc: SidecarRpc,
) -> InviteReceipt:
    """Issue a v3 tailnet invitation on ``target`` using a stable operationId."""
    if not isinstance(target, Binding):
        raise TypeError(f"target must be a Binding, got {type(target).__name__}")
    if not isinstance(grant, InviteGrant):
        raise TypeError(f"grant must be an InviteGrant, got {type(grant).__name__}")
    if not isinstance(op, Op):
        raise TypeError(f"op must be an Op, got {type(op).__name__}")
    if (
        not isinstance(op.operation_id, str)
        or not op.operation_id
        or op.operation_id.strip() != op.operation_id
    ):
        raise ValueError("op.operation_id must be a non-empty trimmed string")
    if not _valid_utf8(op.operation_id, 128):
        raise ForwardingSidecarError(
            "Invalid invite operationId.", code="BAD_REQUEST"
        )
    if not _valid_utf8(target.tailnet_id, 1024, trimmed=True) or not _valid_utf8(
        target.local_scope_id, 1024, trimmed=True
    ):
        raise ForwardingSidecarError(
            "Invalid invite target binding.", code="BAD_REQUEST"
        )
    if not _valid_utf8(grant.space_id, 1024, trimmed=True):
        raise ForwardingSidecarError(
            "Invalid invite space_id.", code="BAD_REQUEST"
        )
    if grant.space_id != target.local_scope_id:
        raise ForwardingSidecarError(
            "Invite grant space_id does not match target local_scope_id.",
            code="BAD_REQUEST",
        )
    if not _valid_positive_int(grant.expires_at_ms):
        raise ForwardingSidecarError(
            "Invalid invite expires_at_ms.", code="BAD_REQUEST"
        )
    bound_values = (
        grant.bound_owner,
        grant.bound_subject,
        grant.bound_client_public,
    )
    present = sum(value is not None for value in bound_values)
    if present not in (0, 3):
        raise ForwardingSidecarError(
            "Bound invite requires all three binding fields or none.",
            code="BAD_REQUEST",
        )
    is_bound = present == 3
    params: dict[str, Any] = {
        "operationId": op.operation_id,
        "tailnetId": target.tailnet_id,
        "spaceId": grant.space_id,
        "expiresAtMs": grant.expires_at_ms,
    }
    if grant.existing_member:
        params["existingMember"] = True
    if is_bound:
        if (
            not _valid_utf8(grant.bound_owner, 1024)
            or not _valid_bare_uid(grant.bound_subject)
            or not _valid_nodekey(grant.bound_client_public)
        ):
            raise ForwardingSidecarError(
                "Invalid bound invite parameters.", code="BAD_REQUEST"
            )
        params["boundOwner"] = grant.bound_owner
        params["boundSubject"] = grant.bound_subject
        params["boundClientPublic"] = grant.bound_client_public

    raw = rpc.request("invite-create", params, deadline=op.deadline)
    invite = _validate_invite_response(
        raw,
        target=target,
        grant=grant,
        is_bound=is_bound,
    )
    return InviteReceipt(
        target=target,
        operation_id=op.operation_id,
        space_id=grant.space_id,
        invite_id=str(invite["inviteId"]),
        expires_at_ms=int(invite["expiresAtMs"]),
        invite=invite,
        bound=is_bound,
    )


__all__ = ["invite_tailnet"]
