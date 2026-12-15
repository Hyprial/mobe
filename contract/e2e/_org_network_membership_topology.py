# Decision record (F2 staging topology, baseline sets, and v2 locator, 2026-12-14):
# - Implements canonical lowercase UUID4 validation, strict mobe-org:v2 address
#   decoding/verification (aligned with frozen C2 and D shared vector), synthetic
#   mobe-org:v1 token construction for version-boundary refusal controls, per-home
#   baseline network snapshots (so login-created default networks never pollute
#   target-group isolation or delta assertions), OrgFS seat preservation checks,
#   inherited-child org creation, and authority org.remove preview/confirm with
#   one bounded retry on MEMBERSHIP_SIDECAR_TIMEOUT.
# - Every daemon_request call uses a literal declared method name and a dict
#   literal with declared schema keys only.
# - Returns only derived booleans, counts, states, and timings in evidence;
#   raw UUIDs, locators, and identities are kept private and added to protected.
"""Topology, baseline network sets, strict mobe-org:v2 codec, and org.remove helpers."""

from __future__ import annotations
from uuid import uuid4

import base64
import binascii
import json
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mobe.kernel import RequestPortError

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    ScenarioFailure,
    read_membership_store,
)
from _org_network_membership_probes import (  # noqa: E402
    LEAVE_CONFIRM_TIMEOUT_SECONDS,
    daemon_request,
    raise_if_daemon_registry_fatal,
)

V2_ADDRESS_SCHEME = "mobe-org:v2:"
V1_ADDRESS_SCHEME = "mobe-org:v1:"
_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.ASCII,
)
_NODEKEY_RE = re.compile(r"^nodekey:[0-9a-f]{64}$", re.ASCII)
_ZERO_NODEKEY = "nodekey:" + "0" * 64
_MAILBOX_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$", re.ASCII)
_V2_KEYS = frozenset({"authorityServerPublic", "issuer", "mailboxId", "orgId"})
_RETRYABLE_REMOVE_CODES = frozenset({"MEMBERSHIP_SIDECAR_TIMEOUT"})


@dataclass(frozen=True, slots=True)
class DecodedV2Address:
    """Validated mobe-org:v2 locator fields."""

    org_id: str
    issuer: str
    mailbox_id: str
    authority_server_public: str


@dataclass(frozen=True, slots=True)
class HomeBaseline:
    """Private per-home baseline snapshot captured immediately after login/start."""

    org_space_ids: frozenset[str]
    org_names: frozenset[str]
    tailnet_ids: frozenset[str]
    slot_peers: frozenset[str]
    candidate_peers: frozenset[str]

    def derived_summary(self) -> dict[str, int]:
        """Return secret-free counts suitable for filtered evidence."""

        return {
            "baselineOrgCount": len(self.org_space_ids),
            "baselineTailnetCount": len(self.tailnet_ids),
        }


@dataclass(frozen=True, slots=True)
class OrgSeatSnapshot:
    """Private OrgFS seat and active-device snapshot for seat-preservation checks."""

    role: str
    added_at: str
    seat_count: int
    active_device_count: int


def is_canonical_uuid4(value: object) -> bool:
    """Return True only for canonical lowercase UUID4 strings."""

    return isinstance(value, str) and _UUID4_RE.fullmatch(value) is not None


def _canonical_https_issuer(value: object) -> str | None:
    if not isinstance(value, str) or not value or value.strip() != value:
        return None
    if not value.startswith("https://"):
        return None
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("",)
        or parts.query
        or parts.fragment
    ):
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = parts.hostname if port is None else f"{parts.hostname}:{port}"
    canonical = f"https://{netloc}"
    return canonical if canonical == value else None


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, val in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = val
    return result


def decode_v2_address(token: object) -> DecodedV2Address:
    """Decode and strictly validate a canonical mobe-org:v2 locator."""

    if not isinstance(token, str) or not token.startswith(V2_ADDRESS_SCHEME):
        raise ValueError("address must use mobe-org:v2: scheme")
    encoded = token[len(V2_ADDRESS_SCHEME) :]
    if not encoded or "=" in encoded:
        raise ValueError("v2 payload must be non-empty unpadded base64url")
    padding = "=" * ((4 - (len(encoded) % 4)) % 4)
    try:
        raw_bytes = base64.urlsafe_b64decode(encoded + padding)
    except (binascii.Error, ValueError) as error:
        raise ValueError("invalid base64url payload") from error
    reencoded = base64.urlsafe_b64encode(raw_bytes).rstrip(b"=").decode("ascii")
    if reencoded != encoded:
        raise ValueError("non-canonical base64url encoding")
    try:
        decoded_text = raw_bytes.decode("utf-8")
        parsed = json.loads(decoded_text, object_pairs_hook=_unique_object_pairs)
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError("invalid JSON payload") from error
    if not isinstance(parsed, dict) or set(parsed.keys()) != _V2_KEYS:
        raise ValueError("unexpected field set in v2 address")

    org_id = parsed["orgId"]
    issuer = _canonical_https_issuer(parsed["issuer"])
    mailbox_id = parsed["mailboxId"]
    authority_key = parsed["authorityServerPublic"]

    if not is_canonical_uuid4(org_id):
        raise ValueError("orgId must be a canonical lowercase UUID4")
    if issuer is None:
        raise ValueError("issuer must be a canonical HTTPS origin")
    if not isinstance(mailbox_id, str) or _MAILBOX_ID_RE.fullmatch(mailbox_id) is None:
        raise ValueError("mailboxId is invalid")
    if (
        not isinstance(authority_key, str)
        or _NODEKEY_RE.fullmatch(authority_key) is None
        or authority_key == _ZERO_NODEKEY
    ):
        raise ValueError("authorityServerPublic must be a non-zero lowercase hex nodekey")

    canonical_json = json.dumps(
        {
            "authorityServerPublic": authority_key,
            "issuer": issuer,
            "mailboxId": mailbox_id,
            "orgId": org_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    if decoded_text != canonical_json:
        raise ValueError("JSON payload is not canonical compact sorted UTF-8")

    return DecodedV2Address(
        org_id=org_id,
        issuer=issuer,
        mailbox_id=mailbox_id,
        authority_server_public=authority_key,
    )


def assert_v2_address_matches(
    token: object,
    *,
    expected_org_id: str,
    expected_issuer: str,
    step: str,
    item: str,
) -> DecodedV2Address:
    """Validate token as strict mobe-org:v2 and verify orgId and issuer equality."""

    try:
        decoded = decode_v2_address(token)
    except ValueError:
        raise ScenarioFailure(
            f"{item} did not return a valid canonical mobe-org:v2 address",
            step=step,
            item=item,
            code="ADDRESS_V2_INVALID",
        ) from None
    if decoded.org_id != expected_org_id:
        raise ScenarioFailure(
            f"{item} decoded orgId does not match directory spaceId",
            step=step,
            item=item,
            code="ADDRESS_UUID_MISMATCH",
        )
    if decoded.issuer != expected_issuer:
        raise ScenarioFailure(
            f"{item} decoded issuer does not match staging issuer",
            step=step,
            item=item,
            code="ADDRESS_ISSUER_MISMATCH",
        )
    return decoded


def build_synthetic_v1_address(
    org_name: str,
    issuer: str,
    mailbox_id: str,
    authority_server_public: str,
) -> str:
    """Construct a well-formed synthetic mobe-org:v1 token for version-boundary refusal tests."""

    payload = json.dumps(
        {
            "authorityServerPublic": authority_server_public,
            "issuer": issuer,
            "mailboxId": mailbox_id,
            "org": org_name,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return V1_ADDRESS_SCHEME + base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def _active_tailnet_ids(home: Path) -> frozenset[str]:
    store = read_membership_store(home)
    raw = store.get("tailnets")
    if not isinstance(raw, dict):
        return frozenset()
    ids: set[str] = set()
    for tid, row in raw.items():
        if isinstance(tid, str) and tid and isinstance(row, dict) and row.get("closed") is not True:
            ids.add(tid)
    return frozenset(ids)


def _ps_peer_sets(ps_snapshot: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    forwarding = ps_snapshot.get("forwarding")
    fmap = forwarding if isinstance(forwarding, Mapping) else {}
    slots = fmap.get("slots")
    smap = slots if isinstance(slots, Mapping) else {}
    assigned = smap.get("assigned")
    peers = fmap.get("peers")
    slot_peers: set[str] = set()
    if isinstance(assigned, list):
        for item in assigned:
            if isinstance(item, Mapping):
                peer = item.get("peer")
                if isinstance(peer, str) and peer:
                    slot_peers.add(peer)
    cand_peers: set[str] = set()
    if isinstance(peers, list):
        for item in peers:
            if isinstance(item, Mapping):
                peer = item.get("peer")
                if isinstance(peer, str) and peer:
                    cand_peers.add(peer)
    return frozenset(slot_peers), frozenset(cand_peers)


def capture_home_baseline(
    daemon: IsolatedDaemon,
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> HomeBaseline:
    """Capture per-home baseline orgs, Tailnets, and peer slots privately."""

    call = request_fn or daemon_request
    orgs_resp = call(daemon, "org.list", {})
    raw_orgs = orgs_resp.get("orgs") if isinstance(orgs_resp, Mapping) else []
    space_ids: set[str] = set()
    org_names: set[str] = set()
    if isinstance(raw_orgs, list):
        for row in raw_orgs:
            if not isinstance(row, Mapping):
                continue
            sid = row.get("spaceId")
            if isinstance(sid, str) and sid:
                space_ids.add(sid)
            name = row.get("org") or row.get("name")
            if isinstance(name, str) and name:
                org_names.add(name)
    tailnet_ids = _active_tailnet_ids(daemon.root / "home")
    slot_peers, cand_peers = _ps_peer_sets(daemon.ps())
    return HomeBaseline(
        org_space_ids=frozenset(space_ids),
        org_names=frozenset(org_names),
        tailnet_ids=tailnet_ids,
        slot_peers=slot_peers,
        candidate_peers=cand_peers,
    )


def assert_target_group_absent(
    daemon: IsolatedDaemon,
    baseline: HomeBaseline,
    *,
    target_space_id: str | None = None,
    target_org_name: str | None = None,
    target_peer_device_ids: Iterable[str] = (),
    step: str,
    item: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assert target group seat, Tailnet, slot, and candidate are absent relative to baseline."""

    call = request_fn or daemon_request
    orgs_resp = call(daemon, "org.list", {})
    raw_orgs = orgs_resp.get("orgs")
    if not isinstance(raw_orgs, list):
        raise ScenarioFailure(
            f"{item} org.list returned invalid shape",
            step=step,
            item=f"{item}.org.list",
            code="ORG_LIST_INVALID",
        )
    current_spaces: set[str] = set()
    current_names: set[str] = set()
    for row in raw_orgs:
        if not isinstance(row, Mapping):
            continue
        sid = row.get("spaceId")
        if isinstance(sid, str) and sid:
            current_spaces.add(sid)
        name = row.get("org") or row.get("name")
        if isinstance(name, str) and name:
            current_names.add(name)

    extra_spaces = current_spaces - baseline.org_space_ids
    if (
        (target_space_id and target_space_id in current_spaces)
        or (target_org_name and target_org_name in current_names)
        or extra_spaces
    ):
        raise ScenarioFailure(
            f"{item} holds unexpected target or extra org before join",
            step=step,
            item=f"{item}.org.list",
            code="ORG_LIST_NON_EMPTY",
        )

    current_tailnets = _active_tailnet_ids(daemon.root / "home")
    added_tailnets = current_tailnets - baseline.tailnet_ids
    target_present = bool(target_space_id and target_space_id in current_tailnets)
    if target_present or added_tailnets:
        raise ScenarioFailure(
            f"{item} holds unexpected Tailnet before join",
            step=step,
            item=f"{item}.roster",
            code="ROSTER_NON_EMPTY",
        )

    slot_peers, cand_peers = _ps_peer_sets(daemon.ps())
    target_peers = {p for p in target_peer_device_ids if isinstance(p, str) and p}
    unexpected_slots = (slot_peers - baseline.slot_peers) | (slot_peers & target_peers)
    unexpected_cands = (cand_peers - baseline.candidate_peers) | (cand_peers & target_peers)
    if unexpected_slots or unexpected_cands:
        raise ScenarioFailure(
            f"{item} has unexpected target peer slots or candidates before join",
            step=step,
            item=f"{item}.slots",
            code="SLOTS_NON_EMPTY",
        )
    return {
        "baselineOrgCount": len(baseline.org_space_ids),
        "baselineTailnetCount": len(baseline.tailnet_ids),
        "extraOrgCount": 0,
        "addedTailnetCount": 0,
        "targetRosterPresent": False,
        "targetPeerSlotCount": 0,
        "targetPeerCandidateCount": 0,
    }


def assert_network_delta(
    home: Path,
    baseline: HomeBaseline,
    *,
    expected_added_space_id: str,
    step: str,
    item: str,
) -> dict[str, Any]:
    """Assert active networks equal baseline union {expected_added_space_id}."""

    current = _active_tailnet_ids(home)
    added = current - baseline.tailnet_ids
    if added != {expected_added_space_id}:
        raise ScenarioFailure(
            f"{item} active network delta did not match exact root UUID",
            step=step,
            item=item,
            code="NETWORK_DELTA_MISMATCH",
        )
    return {
        "addedNetworkCount": len(added),
        "addedMatchesRootUuid": True,
    }


def assert_network_set_unchanged(
    home: Path,
    expected_tailnet_ids: frozenset[str],
    *,
    step: str,
    item: str,
) -> dict[str, Any]:
    """Assert active network set is identical after inherited-child join."""

    current = _active_tailnet_ids(home)
    if current != expected_tailnet_ids:
        raise ScenarioFailure(
            f"{item} active network set changed on child join",
            step=step,
            item=item,
            code="UNEXPECTED_CHILD_TAILNET",
        )
    return {
        "networkSetUnchanged": True,
        "activeNetworkCount": len(current),
    }


def read_org_list_row(
    daemon: IsolatedDaemon,
    *,
    org_name: str | None = None,
    space_id: str | None = None,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Match a specific space ID, or its stable directory key when no ID is supplied."""

    call = request_fn or daemon_request
    resp = call(daemon, "org.list", {})
    rows = resp.get("orgs") if isinstance(resp, Mapping) else None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if space_id and row.get("spaceId") == space_id:
            return dict(row)
        if not space_id and org_name and row.get("org") == org_name:
            return dict(row)
    return None


def read_org_seat_snapshot(
    daemon: IsolatedDaemon,
    org_name: str,
    space_id: str,
    owner: str,
    *,
    step: str,
    item: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> OrgSeatSnapshot:
    """Read role, added_at, seat count, and active device count for owner in space_id."""

    call = request_fn or daemon_request
    row = read_org_list_row(daemon, org_name=org_name, space_id=space_id, request_fn=call)
    role = row.get("role") if isinstance(row, Mapping) else None
    if not isinstance(role, str) or not role:
        raise ScenarioFailure(
            f"{item} missing org role in org.list",
            step=step,
            item=f"{item}.role",
            code="SEAT_ROLE_MISSING",
        )
    members_resp = call(daemon, "orgfs.members", {"spaceId": space_id})
    raw_members = members_resp.get("members") if isinstance(members_resp, Mapping) else None
    if not isinstance(raw_members, list):
        raise ScenarioFailure(
            f"{item} orgfs.members returned invalid shape",
            step=step,
            item=f"{item}.members",
            code="ORGFS_MEMBERS_INVALID",
        )
    accepted_users = {owner, f"user:{owner}"}
    matching = [
        m for m in raw_members
        if isinstance(m, Mapping) and m.get("user") in accepted_users
    ]
    if len(matching) != 1:
        raise ScenarioFailure(
            f"{item} expected exactly one OrgFS seat row",
            step=step,
            item=f"{item}.seat",
            code="SEAT_COUNT_INVALID",
        )
    added_at = matching[0].get("added_at")
    if not isinstance(added_at, str) or not added_at:
        raise ScenarioFailure(
            f"{item} OrgFS seat row missing added_at",
            step=step,
            item=f"{item}.addedAt",
            code="SEAT_ADDED_AT_MISSING",
        )
    ls_resp = call(daemon, "orgfs.ls", {"spaceId": space_id, "path": f"directory/devices/{owner}"})
    nodes = ls_resp.get("nodes") if isinstance(ls_resp, Mapping) else []
    active_devices = 0
    if isinstance(nodes, list):
        active_devices = sum(
            1
            for node in nodes
            if isinstance(node, Mapping)
            and node.get("deleted") is not True
            and isinstance(node.get("name"), str)
            and node["name"].endswith(".json")
        )
    return OrgSeatSnapshot(
        role=role,
        added_at=added_at,
        seat_count=len(matching),
        active_device_count=active_devices,
    )


def assert_seat_preserved(
    before: OrgSeatSnapshot,
    after: OrgSeatSnapshot,
    *,
    min_devices: int = 2,
    step: str,
    item: str,
) -> dict[str, Any]:
    """Assert same-account second-device join preserved role and addedAt with >= min_devices."""

    role_unchanged = before.role == after.role
    added_unchanged = before.added_at == after.added_at
    if after.seat_count != 1 or not role_unchanged or not added_unchanged:
        raise ScenarioFailure(
            f"{item} OrgFS seat role or addedAt mutated across second-device join",
            step=step,
            item=item,
            code="SEAT_MUTATED",
        )
    if after.active_device_count < min_devices:
        raise ScenarioFailure(
            f"{item} expected at least {min_devices} active device rows",
            step=step,
            item=f"{item}.devices",
            code="DEVICE_COUNT_MISMATCH",
        )
    return {
        "seatCount": after.seat_count,
        "roleUnchanged": True,
        "addedAtUnchanged": True,
        "activeDeviceCount": after.active_device_count,
    }


def create_accepting_child_org(
    authority: IsolatedDaemon,
    child_org_name: str,
    parent_org_name: str,
    parent_space_id: str,
    *,
    expected_issuer: str,
    protected: set[str],
    step: str,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Create a child org inheriting root Tailnet, enable request policy, and verify v2 address."""

    call = request_fn or daemon_request
    created = call(
        authority,
        "org.create",
        {"name": child_org_name, "spaceId": str(uuid4()), "parent": parent_org_name},
        timeout=30.0,
    )
    child_space_id = created.get("spaceId")
    if not is_canonical_uuid4(child_space_id):
        raise ScenarioFailure(
            "child org.create did not return canonical UUID4 spaceId",
            step=step,
            item="child.org.create",
            code="CHILD_UUID_INVALID",
        )
    assert isinstance(child_space_id, str)
    protected.add(child_space_id)
    if child_space_id == parent_space_id:
        raise ScenarioFailure(
            "child org spaceId must differ from root spaceId",
            step=step,
            item="child.spaceId",
            code="CHILD_UUID_COLLISION",
        )
    list_row = read_org_list_row(authority, space_id=child_space_id, request_fn=call)
    inherited_tailnet = (
        list_row.get("tailnetId") if isinstance(list_row, Mapping) else created.get("tailnetId")
    )
    if inherited_tailnet != parent_space_id:
        raise ScenarioFailure(
            "child org did not inherit root Tailnet ID",
            step=step,
            item="child.tailnetId",
            code="CHILD_TAILNET_MISMATCH",
        )
    call(authority, "org.request_policy.set", {"org": f"group-{child_space_id}", "accept": True}, timeout=30.0)
    addr_resp = call(authority, "org.address", {"org": f"group-{child_space_id}"}, timeout=20.0)
    address = addr_resp.get("address")
    if isinstance(address, str) and address:
        protected.add(address)
    assert_v2_address_matches(
        address,
        expected_org_id=child_space_id,
        expected_issuer=expected_issuer,
        step=step,
        item="child.org.address",
    )
    assert isinstance(address, str)
    return (
        child_space_id,
        address,
        {
            "childUuidValid": True,
            "childSpaceIdDiffersFromRoot": True,
            "childInheritsRootTailnet": True,
            "childAddressMatchesSpaceId": True,
        },
    )


def remove_preview_and_confirm(
    authority: IsolatedDaemon,
    org: str,
    user: str,
    *,
    step: str,
    retry_on_timeout: bool = True,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute org.remove preview and confirm with one bounded retry on sidecar timeout."""

    call = request_fn or daemon_request
    try:
        preview = call(
            authority,
            "org.remove",
            {"org": org, "user": user},
            timeout=LEAVE_CONFIRM_TIMEOUT_SECONDS,
        )
    except RequestPortError as error:
        raise_if_daemon_registry_fatal(error, step=step, item="org.remove.preview", method="org.remove")
        raise ScenarioFailure(
            f"{step} org.remove preview failed",
            step=step,
            item="org.remove.preview",
            code=error.code or "REMOVE_PREVIEW_FAILED",
        ) from None

    if preview.get("phase") != "pending-confirmation":
        raise ScenarioFailure(
            f"{step} org.remove preview did not return pending-confirmation",
            step=step,
            item="org.remove.preview.phase",
            code="REMOVE_PREVIEW_PHASE",
        )
    operation_id = preview.get("operationId")
    device_ids = preview.get("deviceIds")
    if not isinstance(operation_id, str) or not operation_id or not isinstance(device_ids, list):
        raise ScenarioFailure(
            f"{step} org.remove preview missing operationId or deviceIds",
            step=step,
            item="org.remove.preview.operationId",
            code="REMOVE_PREVIEW_INVALID",
        )

    retried = False
    max_attempts = 2 if retry_on_timeout else 1
    receipt: dict[str, Any] | None = None
    for attempt in range(max_attempts):
        try:
            receipt = call(
                authority,
                "org.remove",
                {
                    "org": org,
                    "user": user,
                    "confirmed": True,
                    "operationId": operation_id,
                    "deviceIds": device_ids,
                },
                timeout=LEAVE_CONFIRM_TIMEOUT_SECONDS,
            )
            break
        except RequestPortError as error:
            raise_if_daemon_registry_fatal(error, step=step, item="org.remove.confirm", method="org.remove")
            code = error.code or "REMOVE_CONFIRM_FAILED"
            if code in _RETRYABLE_REMOVE_CODES and attempt + 1 < max_attempts:
                retried = True
                continue
            raise ScenarioFailure(
                f"{step} org.remove confirm failed",
                step=step,
                item="org.remove.confirm",
                code=code,
            ) from None

    if not isinstance(receipt, Mapping) or receipt.get("phase") != "complete":
        raise ScenarioFailure(
            f"{step} org.remove confirm did not complete",
            step=step,
            item="org.remove.confirm.phase",
            code="REMOVE_INCOMPLETE",
        )
    return {
        "phase": "complete",
        "hasOperationId": bool(receipt.get("operationId")),
        "tailnetUnchanged": bool(receipt.get("tailnetUnchanged")),
        "retried": retried,
    }


def _read_json_mapping(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_b2_pending_request_id(
    joiner_home: Path,
    pending_error: RequestPortError,
    *,
    protected: set[str],
    step: str = "s5a-hold",
) -> str:
    """Extract and protect B2's local pending requestId from REQUEST_PENDING and runner-owned outgoing state."""

    err_data = getattr(pending_error, "data", None)
    err_req_id = err_data.get("requestId") if isinstance(err_data, Mapping) else None
    err_req = err_req_id if isinstance(err_req_id, str) and err_req_id.strip() else None

    outgoing_dir = joiner_home / "state" / "org" / "request-mailbox" / "outgoing"
    outgoing_ids: list[str] = []
    if outgoing_dir.is_dir():
        for path in sorted(outgoing_dir.glob("*.json")):
            rec = _read_json_mapping(path)
            if rec is None or "joined" in rec:
                continue
            rid = rec.get("requestId")
            if isinstance(rid, str) and rid.strip():
                outgoing_ids.append(rid.strip())

    if err_req and outgoing_ids and err_req not in outgoing_ids:
        raise ScenarioFailure(
            "B2 REQUEST_PENDING requestId disagreed with local outgoing mailbox record",
            step=step,
            item="b2.request-id",
            code="PENDING_REQUEST_ID_MISMATCH",
        )
    chosen = err_req or (outgoing_ids[0] if len(outgoing_ids) == 1 else None)
    if not chosen:
        raise ScenarioFailure(
            "B2 pending hold did not expose a local requestId",
            step=step,
            item="b2.request-id",
            code="PENDING_REQUEST_ID_MISSING",
        )
    protected.add(chosen)
    return chosen


def wait_s5a_committed_issuance_and_reply(
    authority_home: Path,
    *,
    space_id: str,
    request_id: str,
    owner: str,
    user_id: str,
    timeout: float,
    protected: set[str],
    step: str = "s5a-issue",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Wait boundedly on runner-owned authority home for matching committed issuance and approved reply."""

    mbx_root = authority_home / "state" / "org" / "request-mailbox"
    issuances_dir = mbx_root / "issuances"
    requests_dir = mbx_root / "requests"
    started = time.monotonic()
    deadline = started + timeout
    saw_issuance = False
    saw_reply = False

    while True:
        matched_issuance: tuple[Path, dict[str, Any]] | None = None
        if issuances_dir.is_dir():
            for path in sorted(issuances_dir.glob("*.json")):
                row = _read_json_mapping(path)
                if row is None:
                    continue
                seat = row.get("seatVersion")
                dev_key = row.get("devicePublicKey")
                op_id = row.get("operationId")
                inv_id = row.get("storedInviteId")
                if (
                    row.get("spaceId") == space_id
                    and row.get("tailnetId") == space_id
                    and row.get("requestId") == request_id
                    and row.get("preferredUsername") == owner
                    and row.get("sub") == user_id
                    and row.get("inviteStored") is True
                    and isinstance(op_id, str)
                    and bool(op_id)
                    and isinstance(inv_id, str)
                    and bool(inv_id)
                    and isinstance(seat, Mapping)
                    and seat.get("spaceId") == space_id
                    and seat.get("sub") == user_id
                    and isinstance(dev_key, str)
                    and dev_key.startswith("nodekey:")
                ):
                    matched_issuance = (path, row)
                    saw_issuance = True
                    break

        if matched_issuance is not None and requests_dir.is_dir():
            iss_path, iss_row = matched_issuance
            op_id = str(iss_row["operationId"])
            for path in sorted(requests_dir.glob("*.json")):
                req_row = _read_json_mapping(path)
                if req_row is None:
                    continue
                reply_ct = req_row.get("replyCiphertext")
                if (
                    req_row.get("spaceId") == space_id
                    and req_row.get("requestId") == request_id
                    and req_row.get("operationId") == op_id
                    and req_row.get("sub") == user_id
                    and req_row.get("preferredUsername") == owner
                    and req_row.get("devicePublicKey") == iss_row["devicePublicKey"]
                    and req_row.get("decision") in {"approve", "approved"}
                    and req_row.get("state") == "replied"
                    and req_row.get("terminalCode") is None
                    and isinstance(reply_ct, str)
                    and bool(reply_ct)
                ):
                    saw_reply = True
                    for secret_val in (
                        op_id,
                        str(iss_row["storedInviteId"]),
                        str(iss_row.get("token") or ""),
                        str(iss_row.get("tokenDigest") or ""),
                        str(iss_row["devicePublicKey"]),
                        reply_ct,
                    ):
                        if secret_val:
                            protected.add(secret_val)
                    elapsed = round(max(0.0, time.monotonic() - started), 3)
                    private_match = {
                        "issuancePath": iss_path,
                        "spaceId": space_id,
                        "requestId": request_id,
                        "operationId": op_id,
                        "storedInviteId": str(iss_row["storedInviteId"]),
                        "replyCiphertext": reply_ct,
                    }
                    summary = {
                        "issuanceMatched": True,
                        "inviteStored": True,
                        "seatBound": True,
                        "replyApproved": True,
                        "replyState": "replied",
                        "elapsedSeconds": elapsed,
                    }
                    return private_match, summary

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.1, remaining))

    raise ScenarioFailure(
        "authority did not commit matching bound issuance and approved reply within window",
        step=step,
        item="authority.issuance",
        code="S5A_ISSUANCE_NOT_OBSERVED",
        detail=f"issuance-matched={'true' if saw_issuance else 'false'} reply-replied={'true' if saw_reply else 'false'}",
    )


def assert_s5a_issuance_withdrawn(
    match: Mapping[str, Any],
    *,
    step: str = "s5a-remove",
) -> dict[str, bool]:
    """Verify the exact matched authority issuance record shows seatWithdrawal == complete."""

    iss_path = match.get("issuancePath")
    row = _read_json_mapping(iss_path) if isinstance(iss_path, Path) else None
    if (
        row is None
        or row.get("spaceId") != match.get("spaceId")
        or row.get("requestId") != match.get("requestId")
        or row.get("operationId") != match.get("operationId")
        or row.get("storedInviteId") != match.get("storedInviteId")
        or row.get("seatWithdrawal") != "complete"
    ):
        raise ScenarioFailure(
            "authority removal did not record matching completed seat withdrawal",
            step=step,
            item="authority.withdrawal",
            code="S5A_WITHDRAWAL_NOT_RECORDED",
        )
    return {"withdrawalRecorded": True}


def assert_s5a_negative_used_approved_reply(
    joiner_home: Path,
    *,
    request_id: str,
    expected_reply_ciphertext: str,
    error_code: str,
    step: str = "s5a-redeem",
) -> dict[str, bool]:
    """Reject pending/unissued negatives and verify B2 consumed the previously approved reply."""

    if not error_code or error_code in {"REQUEST_PENDING", "REQUEST_TIMEOUT"}:
        raise ScenarioFailure(
            "S5a negative was pending or timed out rather than withdrawn-reply redemption failure",
            step=step,
            item="b2.redeem",
            code="S5A_PENDING_NOT_WITHDRAWN",
        )
    outgoing_dir = joiner_home / "state" / "org" / "request-mailbox" / "outgoing"
    matched_reply = False
    if outgoing_dir.is_dir():
        for path in sorted(outgoing_dir.glob("*.json")):
            rec = _read_json_mapping(path)
            if rec is None:
                continue
            if (
                rec.get("requestId") == request_id
                and "joined" not in rec
                and rec.get("reply") == expected_reply_ciphertext
            ):
                matched_reply = True
                break
    if not matched_reply:
        raise ScenarioFailure(
            "B2 negative did not consume the previously approved reply",
            step=step,
            item="b2.reply",
            code="S5A_APPROVED_REPLY_NOT_CONSUMED",
        )
    return {"approvedReplyUsed": True}
