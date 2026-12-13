# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - The Tailnet service binds trusted scopes to runtime Binding values.
# - ``attach``, ``detach``, and ``revoke`` remain here for slices 2 and 3 and
#   accept immutable ``Binding`` targets (treating non-root bindings as no-op
#   until personal P1/P3 activates).
"""Transitional attach/detach/revoke helpers over immutable Binding targets."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobe.core.runtime.ports import Binding

from ...policy import ForwardingSidecarError

MembershipRpc = Callable[[str, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class AttachReceipt:
    """Result of attaching this device to a resolved Binding."""

    target: Binding
    tailnet_changed: bool
    redeemed: bool = False
    announced: bool = False
    mapped_peers: tuple[str, ...] = ()
    redialed: bool = False


@dataclass(frozen=True, slots=True)
class DetachReceipt:
    """Result of detaching this device from a resolved Binding."""

    target: Binding
    tailnet_unchanged: bool
    zenoh_rebuilt: bool = False
    tailnet_forgotten: bool = False
    operation_id: str | None = None
    result: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RevokeReceipt:
    """Result of an authority-side member-revoke against a resolved Binding."""

    target: Binding
    operation_id: str
    device_ids: tuple[str, ...]
    tailnet_unchanged: bool
    result: dict[str, Any] | None = None


def _is_active_root(target: Binding) -> bool:
    return target.kind == "root" and target.owns_network and bool(target.tailnet_id)


def attach(
    target: Binding,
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
    if not _is_active_root(target):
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
            from ..migration import redeem_once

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
    target: Binding,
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
    if not _is_active_root(target):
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
    target: Binding,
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
    if not _is_active_root(target) or not devices:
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
    "RevokeReceipt",
    "attach",
    "detach",
    "revoke",
]
