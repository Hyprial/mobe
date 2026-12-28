# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Replaces core/edge/services/forwarding/membership/projection.py with pure
#   snapshot construction and read-only projections over MembershipSnapshot.
# - No directory or liveness fallback: active members, dial candidates, peer
#   key owner resolution, diagnostic observations, and readiness derive solely
#   from sidecar membership-status observations.
"""Read-only tailnet membership snapshot decoding and projections."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import time
from typing import Any

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    MemberRecord,
    MembershipSnapshot,
    Readiness,
    StatusSelection,
    TailnetRow,
)

DAMAGED_CODE = "ROSTER_DAMAGED"
DAMAGED_TEXT = "这台电脑上的组织名单损坏，等组织所有者的设备上线后会自动恢复"
_WAITING_TEXT = (
    "这台管理设备上的组织名单损坏，暂时不和任何设备连接。正在等另一台管理设备（{devices}）上线，取回名单后会自动恢复。"
    "如果那台永久不在，就在这里把它撤下：mobe org authority <组织> --remove <设备编号>；撤到只剩这一台时恢复。"
    "如果几台都有这条提示，只在其中一台上撤下其他的。"
)
LIST_PROBLEMS = {
    DAMAGED_CODE: DAMAGED_TEXT,
    "ROSTER_UNREADABLE": (
        "这台电脑上的组织名单文件暂时读不出，现在连不上组织里的其他设备。请检查磁盘，"
        "以及 membership.json.signed-roster 和 membership.json.signed-roster.copy 的权限；"
        "读得出来后会自动恢复，不用重启"
    ),
}

_PUBLIC_TAILNET_FIELDS = (
    "tailnetId",
    "role",
    "revision",
    "authorityDeviceId",
    "memberReady",
    "leaseRemainingSeconds",
    "activeCount",
    "tombstoneCount",
    "code",
)


def _decode_member(raw: Mapping[str, Any]) -> MemberRecord:
    raw_map = raw.get("clientPublicByServer")
    client_map = (
        {
            str(k): str(v)
            for k, v in raw_map.items()
            if isinstance(k, str) and isinstance(v, str)
        }
        if isinstance(raw_map, Mapping)
        else {}
    )
    revision = raw.get("revision")
    return MemberRecord(
        owner=raw["owner"] if isinstance(raw.get("owner"), str) else "",
        device_id=raw["deviceId"] if isinstance(raw.get("deviceId"), str) else "",
        master_public=raw["masterPublic"]
        if isinstance(raw.get("masterPublic"), str)
        else "",
        server_public=raw["serverPublic"]
        if isinstance(raw.get("serverPublic"), str)
        else "",
        address=raw["address"] if isinstance(raw.get("address"), str) else "",
        state=raw["state"] if isinstance(raw.get("state"), str) else "",
        revision=revision
        if isinstance(revision, int) and not isinstance(revision, bool)
        else None,
        client_public_by_server=client_map,
    )


def _decode_tailnet(raw: Mapping[str, Any]) -> TailnetRow:
    if (
        not isinstance(raw, Mapping)
        or not isinstance(raw.get("tailnetId"), str)
        or not raw["tailnetId"]
    ):
        raise ForwardingSidecarError(
            "Malformed membership status row.", code="INVALID_STATUS"
        )
    raw_members = raw.get("members")
    if raw_members is not None and (
        not isinstance(raw_members, list)
        or any(not isinstance(item, Mapping) for item in raw_members)
    ):
        raise ForwardingSidecarError(
            "Malformed membership roster.", code="INVALID_STATUS"
        )
    members = (
        tuple(_decode_member(item) for item in raw_members)
        if isinstance(raw_members, list)
        else ()
    )
    revision = raw.get("revision")
    lease = raw.get("leaseRemainingSeconds")
    active_count = raw.get("activeCount")
    tombstone_count = raw.get("tombstoneCount")
    role = raw.get("role")
    authority_device_id = raw.get("authorityDeviceId")
    pins = raw.get("authorityDeviceIds")
    if pins is None:
        pins = [authority_device_id] if authority_device_id else []
    elif (
        not isinstance(pins, list) or not pins or authority_device_id not in pins
        or any(not isinstance(item, str) or not item for item in pins)
        or len(pins) != len(set(pins))
    ):
        raise ForwardingSidecarError("Invalid authority list.", code="INVALID_STATUS")
    named: dict[str, tuple[str, ...]] = {}
    for field in ("listedDeviceIds", "removedDeviceIds"):
        ids = raw.get(field) or []
        if not isinstance(ids, list) or any(not isinstance(item, str) or not item for item in ids):
            raise ForwardingSidecarError("Invalid device list.", code="INVALID_STATUS")
        named[field] = tuple(ids)
    code = raw.get("code")
    return TailnetRow(
        tailnet_id=raw["tailnetId"],
        role=role if isinstance(role, str) else None,
        revision=revision
        if isinstance(revision, int) and not isinstance(revision, bool)
        else None,
        authority_device_id=authority_device_id
        if isinstance(authority_device_id, str)
        else None,
        member_ready=raw.get("memberReady") is True,
        closed=raw.get("closed") if isinstance(raw.get("closed"), bool) else None,
        lease_remaining_seconds=(
            lease
            if isinstance(lease, (int, float)) and not isinstance(lease, bool)
            else None
        ),
        active_count=(
            active_count
            if isinstance(active_count, int) and not isinstance(active_count, bool)
            else None
        ),
        tombstone_count=(
            tombstone_count
            if isinstance(tombstone_count, int)
            and not isinstance(tombstone_count, bool)
            else None
        ),
        code=code if isinstance(code, str) else None,
        members=members,
        members_available=raw_members is not None,
        authority_device_ids=tuple(sorted(pins)),
        listed_device_ids=named["listedDeviceIds"],
        removed_device_ids=named["removedDeviceIds"],
        replica_peer=_decode_member(raw["replicaPeer"]) if isinstance(raw.get("replicaPeer"), Mapping) else None,
    )


def snapshot_from_raw(
    raw: Any,
    *,
    selection: StatusSelection,
) -> MembershipSnapshot:
    """Validate and decode one sidecar ``membership-status`` payload."""
    if not isinstance(raw, Mapping):
        raise ForwardingSidecarError(
            "Malformed membership status.", code="INVALID_STATUS"
        )
    rows = raw.get("tailnets")
    if not isinstance(rows, list):
        raise ForwardingSidecarError(
            "Malformed membership status.", code="INVALID_STATUS"
        )
    raw_readiness = raw.get("readiness")
    readiness_map = raw_readiness if isinstance(raw_readiness, Mapping) else {}
    readiness = Readiness(
        sidecar=readiness_map.get("sidecar") is True,
        control=readiness_map.get("control") is True,
        member=readiness_map.get("member") is True,
    )
    decoded = tuple(_decode_tailnet(item) for item in rows)
    return MembershipSnapshot(
        source="sidecar",
        selection=selection,
        readiness=readiness,
        tailnets=decoded,
    )


def active_members(
    status: MembershipSnapshot | Mapping[str, Any],
    *,
    exclude_tailnet_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield the active members with which this device communicates now."""
    if isinstance(status, MembershipSnapshot):
        for member in status.active_members(exclude_tailnet_id=exclude_tailnet_id):
            yield member.to_dict()
        return
    for tailnet in status.get("tailnets", []):
        if (
            exclude_tailnet_id is not None
            and tailnet.get("tailnetId") == exclude_tailnet_id
        ):
            continue
        for member in tailnet.get("members", []):
            if member.get("state") == "active" and row_admits(tailnet, member.get("deviceId")):
                yield member


def row_admits(tailnet: Mapping[str, Any], device_id: Any) -> bool:
    """``TailnetRow.admits`` for the plain form of a status row."""
    if tailnet.get("memberReady") is True:
        return device_id not in (tailnet.get("removedDeviceIds") or ())
    return device_id in (tailnet.get("listedDeviceIds") or ())


def candidates(
    status: MembershipSnapshot | Mapping[str, Any],
    *,
    master_public: str,
    device_id: str,
    exclude_tailnet_id: str | None = None,
) -> dict[str, str]:
    """Compute deterministically ordered dial candidates from active members."""
    peers: dict[str, str] = {}
    if isinstance(status, MembershipSnapshot):
        for row in status.tailnets:
            peer = row.replica_peer
            if peer and row.tailnet_id != exclude_tailnet_id and row.role == "authority" and peer.address:
                peers[peer.device_id] = peer.address
    for member in active_members(status, exclude_tailnet_id=exclude_tailnet_id):
        peer = member["deviceId"]
        if peer == device_id or not member.get("address"):
            continue
        if (master_public, device_id) > (member["masterPublic"], peer):
            peers[peer] = member["address"]
    return peers


def owner_for_key(
    status: MembershipSnapshot | Mapping[str, Any],
    key: str,
    server_public: str,
) -> str | None:
    """Resolve one peer client key to an unambiguous active owner, or None."""
    members = list(active_members(status))
    if not key or any(
        key in (row.get("masterPublic"), row.get("serverPublic")) for row in members
    ):
        return None
    identities = {
        (row["owner"], row["deviceId"])
        for row in members
        if row.get("clientPublicByServer", {}).get(server_public) == key
    }
    return next(iter(identities))[0] if len(identities) == 1 else None


def _list_text(row: Mapping[str, Any]) -> str | None:
    others = sorted(set(row.get("authorityDeviceIds") or ()) - {row.get("authorityDeviceId")})
    if row.get("code") == DAMAGED_CODE and row.get("role") == "authority" and others:
        return _WAITING_TEXT.format(devices="、".join(others))
    return LIST_PROBLEMS.get(row.get("code"))


def newly_damaged(before: Mapping[str, Any], after: Mapping[str, Any], code: str = DAMAGED_CODE) -> list[str]:
    """The networks whose signed device list got this problem between two observations."""
    old, new = (
        {row.get("tailnetId") for row in seen.get("tailnets", []) if row.get("code") == code}
        for seen in (before, after)
    )
    return sorted(new - old)


def list_events(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """One log event for each problem and text that began between two observations."""
    texts = {row.get("tailnetId"): row.get("message") for row in after.get("tailnets", [])}
    for code in LIST_PROBLEMS:
        found = newly_damaged(before, after, code)
        for text in dict.fromkeys(texts[name] for name in found):
            names = [name for name in found if texts[name] == text]
            yield "membership." + code.lower().replace("_", "-"), {"tailnetIds": names, "message": text}


def public_observation(
    status: MembershipSnapshot | Mapping[str, Any],
) -> dict[str, Any]:
    """A diagnostic copy: never publish roster addresses, keys or invite tokens."""
    raw = status.to_dict() if isinstance(status, MembershipSnapshot) else status
    return {
        "readiness": dict(raw.get("readiness", {})),
        "tailnets": [
            {key: row.get(key) for key in _PUBLIC_TAILNET_FIELDS}
            | ({"listedCount": len(row["listedDeviceIds"])} if row.get("listedDeviceIds") else {})
            | ({"message": text} if (text := _list_text(row)) else {})
            for row in raw.get("tailnets", [])
        ],
    }


def readiness_from_observation(
    *,
    current: bool,
    observation: Mapping[str, Any],
    zenoh_active: bool,
    orgfs_active: bool,
    monotonic: float | None = None,
) -> dict[str, Any]:
    """Derive daemon forwarding readiness from the latest sidecar observation."""
    observed_tick = observation.get("observedMonotonic")
    now_monotonic = time.monotonic() if monotonic is None else monotonic
    elapsed = (
        max(0.0, now_monotonic - observed_tick)
        if isinstance(observed_tick, (int, float))
        else float("inf")
    )
    observed = observation.get("readiness", {}) if current else {}
    member = bool(
        any(
            row.get("listedCount")
            or row.get("memberReady") is True
            and (
                row.get("role") == "authority"
                or (row.get("leaseRemainingSeconds") or 0) > elapsed
            )
            for row in observation.get("tailnets", [])
        )
        if current
        else False
    )
    return {
        "sidecar": observed.get("sidecar") is True,
        "control": observed.get("control") is True,
        "member": member,
        "zenoh": zenoh_active,
        "orgfs": orgfs_active,
        "zenohAcl": "not-implemented-0.5.5.1",
        "completeInterOrgIsolation": False,
        "membershipObservedAtMs": observation.get("observedAtMs"),
    }


__all__ = [
    "active_members",
    "candidates",
    "list_events",
    "newly_damaged",
    "owner_for_key",
    "public_observation",
    "readiness_from_observation",
    "row_admits",
    "snapshot_from_raw",
]
