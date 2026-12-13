# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Centralizes owned tailnet initialization and announce with stable
#   operationId replay under core/edge/services/tailnet/lifecycle/create.py.
# - Sub-space bindings (owns_network=False) are strictly no-op without sidecar
#   RPCs or receipt writes.
# - Interrupted creates that committed on the sidecar before the reply returned
#   replay the exact pending receipt on disk so only one tailnet is created and
#   the receipt converges to ``complete``.
"""Owned tailnet creation and idempotent receipt replay."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
import uuid

from mobe.core.edge.services.forwarding.membership.settings import tailnet_settings
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    AllLocal,
    AuthoritySeed,
    Binding,
    CreateReceipt,
    DeviceKeyMaterial,
    MembershipSnapshot,
    Op,
    TailnetDeviceKeyPort,
)

from ..receipts import initialize_once, read_receipt
from ..sidecar import SidecarRpc


def seed_members(
    roster: Mapping[str, Any] | None,
    identity: DeviceKeyMaterial,
    address: str,
) -> list[dict[str, Any]]:
    """Build initial authority-side member rows from an optional owner-cell roster."""
    source = roster if isinstance(roster, Mapping) else {}
    members: list[dict[str, Any]] = []
    invalid_devices: list[str] = []
    for entry in source.values():
        if not isinstance(entry, Mapping):
            continue
        owner = str(entry.get("username") or "").removeprefix("user:")
        for device in entry.get("devices") or ():
            if not isinstance(device, Mapping) or not (
                device.get("serverPublic") or device.get("publicKey")
            ):
                continue
            device_id = str(device.get("deviceUid") or "")
            if owner == identity.owner and not any(
                item["deviceId"] == identity.device_id for item in members
            ):
                device_id = identity.device_id
            master_public = str(device.get("masterPublic") or "")
            server_public = str(
                device.get("serverPublic") or device.get("publicKey") or ""
            )
            if owner == identity.owner and device_id == identity.device_id:
                master_public = identity.client_public
                server_public = identity.server_public
            elif (
                not master_public or not server_public or master_public == server_public
            ):
                invalid_devices.append(device_id or "unknown")
                continue
            members.append(
                {
                    "owner": owner,
                    "deviceId": device_id,
                    "masterPublic": master_public,
                    "serverPublic": server_public,
                    "address": (
                        address
                        if device_id == identity.device_id
                        else str(device.get("address") or "")
                    ),
                    "clientPublicByServer": {},
                    "state": "active",
                    "revision": 1,
                }
            )
    if invalid_devices:
        raise ForwardingSidecarError(
            "Owner roster device is missing distinct authoritative client/server keys.",
            code="MEMBER_CONFLICT",
            details={"deviceIds": sorted(invalid_devices)},
        )
    if not members:
        members = [
            {
                "owner": identity.owner,
                "deviceId": identity.device_id,
                "masterPublic": identity.client_public,
                "serverPublic": identity.server_public,
                "address": address,
                "clientPublicByServer": {},
                "state": "active",
                "revision": 1,
            }
        ]
    return members


def create_tailnet(
    *,
    home: Path,
    target: Binding,
    seed: AuthoritySeed,
    op: Op,
    keys: TailnetDeviceKeyPort,
    rpc: SidecarRpc,
    status_reader: Callable[..., MembershipSnapshot],
) -> CreateReceipt:
    """Ensure an owned tailnet exists locally using stable receipt replay."""
    if (
        not isinstance(op.operation_id, str)
        or not op.operation_id
        or op.operation_id.strip() != op.operation_id
    ):
        raise ValueError("op.operation_id must be a non-empty trimmed string")
    if not target.owns_network:
        return CreateReceipt(
            target=target,
            operation_id=op.operation_id,
            created=False,
            already_initialized=False,
            announced=False,
        )

    def _call(name: str, params: dict[str, Any]) -> dict[str, Any]:
        return rpc.request(name, params, deadline=op.deadline)

    snapshot = status_reader(AllLocal(), deadline=op.deadline)
    if snapshot.source == "unavailable":
        raise ForwardingSidecarError(
            "Tailnet sidecar unavailable.",
            code="MEMBERSHIP_NOT_INITIALIZED",
        )
    existing_row = snapshot.tailnet(target.tailnet_id)
    existing_receipt = read_receipt(home, target.tailnet_id)
    if (
        existing_receipt is not None
        and existing_receipt.get("state") == "skipped"
        and existing_row is None
    ):
        raise ForwardingSidecarError(
            "Membership initialization was skipped.", code="MEMBERSHIP_NOT_INITIALIZED"
        )
    pending = (
        existing_receipt is not None and existing_receipt.get("state") == "pending"
    )
    if pending and "redemption" in existing_receipt:
        raise ForwardingSidecarError(
            "Pending invitation requires join recovery.", code="MEMBER_CONFLICT"
        )
    if existing_row is not None and not pending:
        return CreateReceipt(
            target=target,
            operation_id=op.operation_id,
            created=False,
            already_initialized=True,
            announced=False,
            authority_device_id=existing_row.authority_device_id,
        )

    identity = keys.read_device_identity()
    if identity is None:
        raise ForwardingSidecarError(
            "no device record under the mobe home; run login to provision the device key first",
            code="DEVICE_RECORD_MISSING",
        )
    address = keys.read_own_address()
    if not address:
        raise ForwardingSidecarError(
            "Local address not ready.",
            code="AUTHORITY_UNREACHABLE",
        )
    if pending:
        params = existing_receipt["params"]
        if (
            params.get("tailnetId") != target.tailnet_id
            or params.get("operationId") != op.operation_id
        ):
            raise ForwardingSidecarError(
                "A different initialization is pending.", code="OPERATION_CONFLICT"
            )
    else:
        members = seed_members(seed.roster, identity, address)
        authority_member = next(
            (
                member
                for member in members
                if member["deviceId"] == identity.device_id
                and member["owner"] == identity.owner
            ),
            None,
        )
        if authority_member is None:
            raise ForwardingSidecarError(
                "Authority device missing from the owner roster.",
                code="MEMBER_CONFLICT",
            )
        control_port = (
            seed.control_port
            if seed.control_port is not None
            else tailnet_settings(home)["controlPort"]
        )
        authority = {
            key: authority_member[key]
            for key in ("owner", "deviceId", "masterPublic", "serverPublic", "address")
        } | {"controlPort": control_port}
        params = {
            "operationId": op.operation_id,
            "tailnetId": target.tailnet_id,
            "authority": authority,
            "members": members,
            "migration": {
                "source": seed.migration_source,
                "sourceDigest": seed.source_digest,
                "completed": True,
            },
        }
    initialize_once(home, params, _call, initialized=existing_row is not None)
    _call(
        "member-announce",
        {
            "operationId": uuid.uuid4().hex,
            "tailnetId": target.tailnet_id,
            "address": address,
            "clientPublicByServer": {},
        },
    )
    return CreateReceipt(
        target=target,
        operation_id=op.operation_id,
        created=True,
        already_initialized=False,
        announced=True,
        authority_device_id=identity.device_id,
    )


__all__ = ["create_tailnet", "seed_members"]
