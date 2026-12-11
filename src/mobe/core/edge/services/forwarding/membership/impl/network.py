# Decision record (org-network-membership slice 2, 2026-12-11):
# - Implements the internal daemon-only resolve/attach/detach/revoke surface
#   described in docs/design/org-network-membership-2026-12-11.md sections 2
#   and 6.  Operates strictly on the Zenoh and Tailcat layers and never reads
#   or writes OrgFS.
# - MembershipTarget models root, sub, and personal as data: only root owns
#   network mutations; sub inherits the root tailnetId and is a no-op for
#   direct network operations; personal is a placeholder no-op in slices 0-5.
# - The public face lives at forwarding/membership/__init__.py (declared in
#   DECLARED_CORE_FACES) rather than an 8th direct file interface.py because
#   forwarding/membership/ already sits at the 7-direct-file structural limit
#   and its six resident modules are pinned by the resident inventory gate.
"""Internal root-scoped network membership surface (resolve/attach/detach/revoke)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ...policy import ForwardingSidecarError
from ..migration import redeem_once

TargetKind = Literal["personal", "root", "sub"]
MembershipRpc = Callable[[str, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class MembershipTarget:
    """Resolved network membership unit keyed by root space."""

    root_space_id: str
    kind: TargetKind
    tailnet_id: str | None
    network_owned: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "rootSpaceId": self.root_space_id,
            "kind": self.kind,
            "tailnetId": self.tailnet_id,
            "networkOwned": self.network_owned,
        }


@dataclass(frozen=True, slots=True)
class AttachReceipt:
    """Result of attaching this device to a resolved membership target."""

    target: MembershipTarget
    tailnet_changed: bool
    redeemed: bool = False
    announced: bool = False
    mapped_peers: tuple[str, ...] = ()
    redialed: bool = False


@dataclass(frozen=True, slots=True)
class DetachReceipt:
    """Result of detaching this device from a resolved membership target."""

    target: MembershipTarget
    tailnet_unchanged: bool
    zenoh_rebuilt: bool = False
    tailnet_forgotten: bool = False
    operation_id: str | None = None
    result: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RevokeReceipt:
    """Result of an authority-side member-revoke against a resolved target."""

    target: MembershipTarget
    operation_id: str
    device_ids: tuple[str, ...]
    tailnet_unchanged: bool
    result: dict[str, Any] | None = None


def resolve(
    org: str | MembershipTarget | None = None,
    *,
    space_id: str | None = None,
    parent_org: str | None = None,
    tailnet_id: str | None = None,
    kind: TargetKind | None = None,
) -> MembershipTarget:
    """Resolve an org or personal descriptor into a root-scoped MembershipTarget."""
    if isinstance(org, MembershipTarget):
        return org
    if kind is not None and kind not in ("personal", "root", "sub"):
        raise ValueError(f"unsupported membership target kind: {kind!r}")
    if kind == "personal" or (
        kind is None
        and org == "personal"
        and space_id is None
        and parent_org is None
        and tailnet_id is None
    ):
        return MembershipTarget(
            root_space_id=space_id or "",
            kind="personal",
            tailnet_id=None,
            network_owned=False,
        )
    is_sub = (
        kind == "sub"
        or parent_org is not None
        or (
            tailnet_id is not None
            and space_id is not None
            and tailnet_id != space_id
        )
    )
    if is_sub:
        if kind == "root":
            raise ValueError("root membership target cannot have a parent or inherited tailnet")
        if not isinstance(tailnet_id, str) or not tailnet_id:
            raise ValueError("sub membership target requires an inherited root tailnet_id")
        if space_id is not None and tailnet_id == space_id:
            raise ValueError("sub membership target tailnet_id must differ from its local space_id")
        return MembershipTarget(
            root_space_id=tailnet_id,
            kind="sub",
            tailnet_id=tailnet_id,
            network_owned=False,
        )
    effective = space_id if isinstance(space_id, str) and space_id else tailnet_id
    if not isinstance(effective, str) or not effective:
        raise ValueError("root membership target requires a non-empty space_id")
    return MembershipTarget(
        root_space_id=effective,
        kind="root",
        tailnet_id=effective,
        network_owned=True,
    )


def attach(
    target: MembershipTarget,
    *,
    invite: Mapping[str, Any] | None,
    home: Path | None = None,
    rpc: MembershipRpc | None = None,
    resuming: bool = False,
    on_redeemed: Callable[[], None] | None = None,
    announce: Callable[[str], Any] | None = None,
    peers: Callable[[str], Mapping[str, str]] | None = None,
    map_peer: Callable[[str, str], Any] | None = None,
    redial: Callable[[], None] | None = None,
    redeem: Callable[[Mapping[str, Any] | None], Any] | None = None,
) -> AttachReceipt:
    """Attach this device to ``target`` in tailnet -> zenoh order."""
    if not target.network_owned or target.tailnet_id is None:
        return AttachReceipt(target=target, tailnet_changed=False)
    tailnet_id = target.tailnet_id
    redeemed = False
    if not resuming and (invite is not None or redeem is not None):
        if invite is not None:
            invite_tailnet = invite.get("tailnetId")
            if invite_tailnet is not None and invite_tailnet != tailnet_id:
                raise ForwardingSidecarError(
                    "Invite tailnetId does not match resolved target.",
                    code="BAD_REQUEST",
                )
        if redeem is not None:
            redeem(invite)
        else:
            if rpc is None:
                raise ForwardingSidecarError(
                    "Tailnet sidecar unavailable.",
                    code="MEMBERSHIP_NOT_INITIALIZED",
                )
            if home is None:
                raise ValueError("home is required to redeem an invite")
            assert invite is not None
            redeem_once(Path(home), dict(invite), rpc)
        redeemed = True
        if on_redeemed is not None:
            on_redeemed()
    announced = False
    if announce is not None:
        announce(tailnet_id)
        announced = True
    mapped: list[str] = []
    if peers is not None:
        for peer, address in sorted(peers(tailnet_id).items()):
            if map_peer is None:
                raise ValueError("map_peer is required when peers are provided")
            map_peer(peer, address)
            mapped.append(peer)
    redialed = False
    if redial is not None:
        redial()
        redialed = True
    return AttachReceipt(
        target=target,
        tailnet_changed=redeemed or announced,
        redeemed=redeemed,
        announced=announced,
        mapped_peers=tuple(mapped),
        redialed=redialed,
    )


def detach(
    target: MembershipTarget,
    *,
    operation_id: str,
    rpc: MembershipRpc | None = None,
    rebuild_zenoh: Callable[[str], None] | None = None,
    other_tailnet_ids: Iterable[str | None] = (),
    clear_local_state: Callable[[str], None] | None = None,
) -> DetachReceipt:
    """Detach this device from ``target`` in zenoh -> tailnet order."""
    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError("operation_id must be a non-empty string")
    if not target.network_owned or target.tailnet_id is None:
        return DetachReceipt(
            target=target,
            tailnet_unchanged=True,
            operation_id=operation_id,
        )
    tailnet_id = target.tailnet_id
    if any(other == tailnet_id for other in other_tailnet_ids if other is not None):
        return DetachReceipt(
            target=target,
            tailnet_unchanged=True,
            operation_id=operation_id,
        )
    if rebuild_zenoh is None:
        raise ValueError("rebuild_zenoh is required to detach an owned root target")
    if rpc is None:
        raise ForwardingSidecarError(
            "Tailnet sidecar unavailable.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    rebuild_zenoh(tailnet_id)
    try:
        result = rpc(
            "tailnet-forget",
            {
                "operationId": operation_id,
                "tailnetId": tailnet_id,
                "left": True,
            },
        )
    except ForwardingSidecarError as error:
        if error.code != "MEMBERSHIP_NOT_INITIALIZED":
            raise
        result = {"tailnetId": tailnet_id, "forgotten": True, "absent": True}
    if clear_local_state is not None:
        clear_local_state(tailnet_id)
    return DetachReceipt(
        target=target,
        tailnet_unchanged=False,
        zenoh_rebuilt=True,
        tailnet_forgotten=True,
        operation_id=operation_id,
        result=result,
    )


def _normalize_device_ids(device_id: str | Sequence[str]) -> tuple[str, ...]:
    if isinstance(device_id, str):
        return (device_id,) if device_id else ()
    devices = tuple(device_id)
    if any(not isinstance(item, str) or not item for item in devices):
        raise ValueError("device_id entries must be non-empty strings")
    return devices


def revoke(
    target: MembershipTarget,
    device_id: str | Sequence[str],
    *,
    operation_id: str,
    rpc: MembershipRpc | None = None,
    expected_revision: int | None = None,
    reason: str = "operator-removal",
    confirmed: bool = True,
) -> RevokeReceipt:
    """Authority-side member-revoke against ``target``."""
    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError("operation_id must be a non-empty string")
    devices = _normalize_device_ids(device_id)
    if not target.network_owned or target.tailnet_id is None or not devices:
        return RevokeReceipt(
            target=target,
            operation_id=operation_id,
            device_ids=(),
            tailnet_unchanged=True,
            result=None,
        )
    if rpc is None:
        raise ForwardingSidecarError(
            "Tailnet sidecar unavailable.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    params: dict[str, Any] = {
        "operationId": operation_id,
        "tailnetId": target.tailnet_id,
        "deviceIds": list(devices),
        "reason": reason,
        "confirmed": confirmed,
    }
    if expected_revision is not None:
        params["expectedRevision"] = expected_revision
    result = rpc("member-revoke", params)
    return RevokeReceipt(
        target=target,
        operation_id=operation_id,
        device_ids=devices,
        tailnet_unchanged=False,
        result=result,
    )


__all__ = [
    "AttachReceipt",
    "DetachReceipt",
    "MembershipTarget",
    "RevokeReceipt",
    "TargetKind",
    "attach",
    "detach",
    "resolve",
    "revoke",
]
