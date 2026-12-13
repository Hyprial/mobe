# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - The Tailnet service binds trusted scopes to runtime Binding values.
# - Organization join owns the consumption checkpoint between redemption and
#   announcement. Forwarding attaches peers only after that stage succeeds.
# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Retired transitional detach/revoke helpers and DetachReceipt/RevokeReceipt
#   now that local departure and member revocation route through
#   TailnetLeavePort and TailnetRevokePort.  Retained attach/AttachReceipt so
#   peer mapping, redial, and the actor-turn-waits wiring row remain intact.
"""Transitional attach helper over immutable Binding targets."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mobe.core.runtime.ports import Binding


@dataclass(frozen=True, slots=True)
class AttachReceipt:
    """Result of attaching this device to a resolved Binding."""

    target: Binding
    mapped_peers: tuple[str, ...] = ()
    redialed: bool = False


def attach(
    target: Binding,
    *,
    peers: Callable[[str], Mapping[str, str]] | None = None,
    map_peer: Callable[[str, str], Any] | None = None,
    redial: Callable[[], None] | None = None,
) -> AttachReceipt:
    """Map peers from the root Tailnet before asking Zenoh to redial."""
    if target.kind not in ("root", "sub") or not target.tailnet_id:
        return AttachReceipt(target=target)
    tailnet_id = target.tailnet_id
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
        mapped_peers=tuple(mapped),
        redialed=redialed,
    )


__all__ = [
    "AttachReceipt",
    "attach",
]
