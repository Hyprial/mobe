"""Confirmation and local recovery for a member's own departure."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from mobe.identity import ACTION_LEAVE, RESOURCE_ORG_SELF, directory_owner_principal, org_space_name
from mobe.kernel import atomic_json_write, fsync_directory

from ..create.sub_org import effective_tailnet_id
from ..directory import current_member_added_at
from ..state import add_left_org, read_left_orgs
from .binding import require_bound_org_cell
from .deletion import depart_deleted_org


def _path(home: Path, org: str) -> Path:
    name = org_space_name(org)
    digest = hashlib.sha256(name.encode()).hexdigest()
    return home / "state" / "org" / "member-leave" / f"{digest}.json"


def _load(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return None


def _save(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_json_write(path, record)
    fsync_directory(path.parent)
    fsync_directory(path.parent.parent)


def _stale() -> None:
    from ..service import OrgNetworkError

    raise OrgNetworkError("REMOVAL_CONFIRMATION_STALE", "Preview this departure and confirm its exact operation.")


def require_settled_departure(service: Any, org: str, tailnet_id: str) -> None:
    from ..service import OrgNetworkError

    path = _path(service._home, org)
    for candidate in path.parent.glob("*.json"):
        operation = _load(candidate)
        if operation is None or operation["receipt"]["phase"] != "orgfs-pending":
            continue
        receipt = operation["receipt"]
        if candidate == path or receipt["tailnetId"] == tailnet_id:
            raise OrgNetworkError("unavailable", "Finish the local org departure before rejoining.")


def _binding(service: Any, org: str, space: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    from ..service import OrgNetworkError

    if directory_owner_principal(space.owner) == directory_owner_principal(service._owner):
        raise OrgNetworkError("LAST_AUTHORITY_REFUSED", "The organization owner must delete or transfer it before leaving.")
    acl = service._require_acl_space(org)
    tailnet_id = effective_tailnet_id(service._fs, service._home, org, space_id=space.space_id)
    try:
        status = service._tailnet_call("membership-status", {})
    except OrgNetworkError:
        status = {"tailnets": []}
    tailnet = next((row for row in status["tailnets"] if row["tailnetId"] == tailnet_id), {})
    pinned = service._leave_authority_pin(tailnet_id) if service._leave_authority_pin else None
    live = tailnet.get("authorityDeviceId")
    if service._node_id in (live, pinned) or tailnet.get("role") == "authority":
        raise OrgNetworkError("LAST_AUTHORITY_REFUSED", "Transfer the pinned Tailnet authority before leaving.")
    authority = live or pinned
    if not isinstance(authority, str) or not authority or (live and pinned and live != pinned):
        raise OrgNetworkError("AUTHORITY_REQUIRED", "No consistent local Tailnet authority binding for this organization.")
    device_ids = [
        row["deviceId"] for row in tailnet.get("members", ())
        if tailnet_id == space.space_id and row["deviceId"] == service._node_id
        and row["state"] == "active"
    ]
    receipt = {
        "org": org, "spaceId": space.space_id, "tailnetId": tailnet_id,
        "owner": service._owner, "deviceIds": device_ids, "tailnetUnchanged": True,
    }
    if authority is not None:
        receipt["authorityDeviceId"] = authority
    return receipt, {
        "aclId": acl.space_id,
        "spaceOwner": space.owner,
        "nodeId": service._node_id,
        "memberAddedAt": current_member_added_at(service._fs.members(space.space_id), service._owner),
    }


def _finish(service: Any, path: Path, operation: dict[str, Any]) -> dict[str, Any]:
    from ..service import OrgNetworkError

    receipt = operation["receipt"]
    if service._discard_member_replicas is None:
        raise OrgNetworkError("unavailable", "Local organization replica cleanup is unavailable.")
    exclusive = not _has_other_tailnet_reference(service, receipt)
    prepare = service._leave_prepare_detach
    if exclusive and prepare is not None:
        prepare(receipt["tailnetId"], receipt["operationId"], receipt["owner"],
                operation["binding"]["nodeId"], receipt["authorityDeviceId"])
    service._discard_member_replicas(
        receipt["org"], receipt["spaceId"], operation["binding"]["aclId"],
        expected_owner=operation["binding"]["spaceOwner"], operation_id=receipt["operationId"],
    )
    add_left_org(service._home, receipt["org"])
    if exclusive:
        if service._leave_settle_detach is not None:
            service._leave_settle_detach(receipt["tailnetId"], receipt["operationId"])
        elif service._leave_clear_redemption is not None:
            service._leave_clear_redemption(receipt["tailnetId"])
    receipt = {**receipt, "phase": "complete"}
    _save(path, {**operation, "receipt": receipt})
    return receipt


def _has_other_tailnet_reference(service: Any, receipt: dict[str, Any]) -> bool:
    for org in service._orgs():
        space = service._require_space(org)
        if space.space_id == receipt["spaceId"]:
            continue
        if effective_tailnet_id(service._fs, service._home, org, space_id=space.space_id) == receipt["tailnetId"]:
            return True
    return False


def leave_org(
    service: Any, org: str, *, confirmed: bool, operation_id: str | None,
    device_ids: list[str] | None,
) -> dict[str, Any]:
    path = _path(service._home, org)
    saved = _load(path)
    previous = saved["receipt"] if saved is not None else {}
    matches = (
        previous.get("operationId") == operation_id and previous.get("deviceIds") == device_ids
    )
    if previous.get("owner") == service._owner:
        if previous["phase"] == "complete" and org in read_left_orgs(service._home):
            if confirmed and not matches:
                _stale()
            return previous
        if previous["phase"] == "orgfs-pending":
            if not confirmed or not matches or saved["binding"]["nodeId"] != service._node_id:
                _stale()
            return _finish(service, path, saved)

    service._require_allows(org=org, action=ACTION_LEAVE, resource=RESOURCE_ORG_SELF)
    space = service._require_space(org)
    departed = depart_deleted_org(service, org, space)
    if departed is not None:
        return departed
    require_bound_org_cell(service, org, space.space_id)
    if confirmed and (not previous or not matches):
        _stale()
    receipt, binding = _binding(service, org, space)
    unchanged = (
        previous.get("phase") == "pending-confirmation"
        and all(previous.get(key) == value for key, value in receipt.items() if not confirmed or key != "deviceIds")
        and saved["binding"] == binding
    )
    if confirmed:
        if not matches or not unchanged:
            _stale()
        operation = {"receipt": {**previous, "phase": "orgfs-pending", "confirmed": True}, "binding": binding}
        _save(path, operation)
        if service._leave_notice is not None:
            service._leave_notice(receipt["tailnetId"], receipt["spaceId"])
        return _finish(service, path, operation)
    if unchanged:
        return previous
    receipt.update(operationId=uuid.uuid4().hex, phase="pending-confirmation", confirmed=False)
    _save(path, {"receipt": receipt, "binding": binding})
    return receipt
