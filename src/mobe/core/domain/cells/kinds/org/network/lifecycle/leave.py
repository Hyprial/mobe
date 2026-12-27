# Decision record (org-network-membership slice 3, 2026-12-11):
# - Confirmed self-leave runs in orgfs -> zenoh -> tailnet order outside the
#   org cell actor turn: write self-authored leave request and flush its
#   single broadcast, discard local OrgFS copies and record leftOrgs, then
#   detach Zenoh and send tailnet-forget {left: true}.
# - No authority ACK wait, outbox, retries or durable queue; offline publish
#   is accepted by design (KP-373). Existing orgfs-pending journals resume
#   idempotently across crashes or already-forgotten sidecar memberships.
# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Routes status lookup, authority pin inspection, tailnet-forget, and
#   exclusive local redemption cleanup through TailnetStatusPort and
#   TailnetLeavePort without duplicating cleanup between leave_settle and
#   leave_complete.
# Decision record (tailnet-no-divergence, 2026-12-14):
# - Resolve leave target ownership before discarding local OrgFS replicas in
#   settle_leave and persist ownsNetwork on legacy journals before discard so
#   pre-discard and post-discard retries never lose inherited topology.
# - At the persisted legacy journal boundary only (when ownsNetwork is absent),
#   a stored non-root targetKind marks the journal non-owning without live
#   business-kind dispatch.
# Decision record (agent cells on leave, 2026-12-24):
# - Before the leave request is written, and only while requestCommitted is
#   unset, the injected cell-runtime function withdraws this device's Agent
#   documents from the space, so the one existing broadcast carries both. It
#   is best effort and runs once per attempt: any exception is logged once and
#   swallowed here and nowhere else, and the receipt does not change. Without
#   the function the leave is as before.
# - The function marks the space so that the cell thread stops publishing
#   there. The mark is cleared when writing the request raises, so publication
#   resumes, and after the local copies are discarded and the organization is
#   recorded as left, on the first attempt or a resumed one. It stays while a
#   written request waits for a resume.
"""Confirmation and local recovery for a member's own departure."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from mobe.core.runtime.ports import LocalReferences, Op, TailnetError
from mobe.identity import ACTION_LEAVE, RESOURCE_ORG_SELF, directory_owner_principal, org_space_name
from mobe.kernel import atomic_json_write, fsync_directory

from ..directory import current_member_added_at
from ..state import add_left_org, read_left_orgs
from .binding import require_bound_org_cell
from .deletion import depart_deleted_org, other_tailnet_ids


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


def require_settled_departure(service: Any, org: str) -> None:
    from ..service import OrgNetworkError

    operation = _load(_path(service._home, org))
    if operation is not None and operation["receipt"]["phase"] == "orgfs-pending":
        raise OrgNetworkError("unavailable", "Finish the local org departure before rejoining.")


def _binding(service: Any, org: str, space: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    from ..service import OrgNetworkError

    if directory_owner_principal(space.owner) == directory_owner_principal(service._owner):
        raise OrgNetworkError("LAST_AUTHORITY_REFUSED", "The organization owner must delete or transfer it before leaving.")
    acl = service._require_acl_space(org)
    target = service._resolve_leave_target(org, space_id=space.space_id)
    tailnet_id = target.tailnet_id
    if not tailnet_id:
        tailnet = None
    else:
        try:
            snapshot = service._tailnet_status(target)
        except OrgNetworkError:
            tailnet = None
        else:
            tailnet = snapshot.tailnet(tailnet_id)
    pinned = service._tailnet_port().authority_pin(target) if tailnet_id else None
    live = tailnet.authority_device_id if tailnet is not None else None
    role = tailnet.role if tailnet is not None else None
    if service._node_id in (live, pinned) or role == "authority":
        raise OrgNetworkError("LAST_AUTHORITY_REFUSED", "Transfer the pinned Tailnet authority before leaving.")
    authority = live or pinned
    if not isinstance(authority, str) or not authority or (live and pinned and live != pinned):
        raise OrgNetworkError("AUTHORITY_REQUIRED", "No consistent local Tailnet authority binding for this organization.")
    device_ids = [
        row.device_id for row in (tailnet.members if tailnet is not None else ())
        if tailnet_id == space.space_id and row.device_id == service._node_id
        and row.state == "active"
    ]
    other_tailnets = other_tailnet_ids(service, exclude_org=org)
    tailnet_unchanged = (
        not target.owns_network
        or not tailnet_id
        or tailnet_id in other_tailnets
    )
    receipt = {
        "org": org, "spaceId": space.space_id, "tailnetId": tailnet_id,
        "owner": service._owner, "deviceIds": device_ids, "tailnetUnchanged": tailnet_unchanged,
    }
    if authority is not None:
        receipt["authorityDeviceId"] = authority
    return receipt, {
        "aclId": acl.space_id,
        "spaceOwner": space.owner,
        "nodeId": service._node_id,
        "memberAddedAt": current_member_added_at(service._fs.members(space.space_id), service._owner),
        "ownsNetwork": target.owns_network,
    }


def _pending(service: Any, org: str, operation_id: str) -> tuple[Path, dict[str, Any]]:
    path = _path(service._home, org)
    saved = _load(path)
    receipt = saved["receipt"] if saved is not None else {}
    if (
        receipt.get("owner") != service._owner or receipt.get("operationId") != operation_id
        or saved["binding"]["nodeId"] != service._node_id
    ):
        _stale()
    return path, saved


def _legacy_journal_non_owning(binding: dict[str, Any]) -> bool:
    raw = binding.get("targetKind")
    return isinstance(raw, str) and raw != "root"


def _leave_target_from_operation(service: Any, receipt: dict[str, Any], binding: dict[str, Any]):
    from ..create.sub_org import sub_org_binding

    space_id = receipt.get("spaceId")
    tailnet_id = receipt.get("tailnetId")
    parent_org, _ = sub_org_binding(
        service._fs,
        service._home,
        receipt["org"],
        space_id=space_id if isinstance(space_id, str) and space_id else None,
    )
    recorded_owns = binding.get("ownsNetwork")
    if isinstance(recorded_owns, bool):
        owns_network = (
            recorded_owns
            and isinstance(space_id, str)
            and bool(space_id)
            and isinstance(tailnet_id, str)
            and tailnet_id == space_id
            and parent_org is None
        )
    else:
        owns_network = (
            recorded_owns is None
            and not _legacy_journal_non_owning(binding)
            and isinstance(space_id, str)
            and bool(space_id)
            and isinstance(tailnet_id, str)
            and tailnet_id == space_id
            and parent_org is None
        )
    return service._resolve_leave_target(
        receipt["org"],
        space_id=space_id,
        parent_org=parent_org,
        tailnet_id=tailnet_id,
        owns_network=owns_network,
    )


def _write_and_publish_leave_request(
    service: Any, receipt: dict[str, Any], binding: dict[str, Any]
) -> bool:
    space_id = receipt["spaceId"]
    if not any(space.space_id == space_id for space in service._fs.spaces()):
        return False
    record: dict[str, Any] = {
        "org": receipt["org"],
        "user": service._owner,
        "deviceId": service._node_id,
        "requestedAt": service._now().isoformat(),
        "operationId": receipt["operationId"],
    }
    member_added_at = binding.get("memberAddedAt")
    if isinstance(member_added_at, str) and member_added_at:
        record["memberAddedAt"] = member_added_at
    try:
        service._store.put_leave_request(receipt["org"], service._owner, record)
    except Exception as error:
        if getattr(error, "code", None) in {"unknown-space", "not-a-member"}:
            return False
        raise
    flush = getattr(service._fs, "flush_broadcasts", None)
    if callable(flush):
        flush(space_id, timeout=5.0)
    return True


def _agent_cells(service: Any, receipt: dict[str, Any], *, finished: bool = False) -> None:
    departure = getattr(service, "_agent_cell_departure", None)
    if departure is None:
        return
    try:
        departure(receipt["spaceId"], finished=finished)
    except Exception as error:
        service._log(
            "warn",
            "org",
            "org.leave.agent-withdrawal-failed",
            org=receipt["org"],
            errorType=type(error).__name__,
        )


def settle_leave(service: Any, org: str, operation_id: str) -> None:
    """Write and publish the leave record, discard local copies, then detach Zenoh and Tailcat."""
    from ..service import OrgNetworkError

    path, operation = _pending(service, org, operation_id)
    receipt = operation["receipt"]
    binding = operation["binding"]
    if receipt["phase"] == "complete":
        return
    if receipt["phase"] != "orgfs-pending":
        _stale()
    target = _leave_target_from_operation(service, receipt, binding)
    if not binding.get("requestCommitted"):
        _agent_cells(service, receipt)
        try:
            written = _write_and_publish_leave_request(service, receipt, binding)
        except Exception:
            _agent_cells(service, receipt, finished=True)
            raise
        if written:
            binding = {**binding, "requestCommitted": True}
            operation = {**operation, "binding": binding}
            _save(path, operation)
    if service._discard_member_replicas is None:
        raise OrgNetworkError("unavailable", "Local organization replica cleanup is unavailable.")
    if not isinstance(binding.get("ownsNetwork"), bool):
        binding = {**binding, "ownsNetwork": target.owns_network}
        operation = {**operation, "binding": binding}
        _save(path, operation)
    service._discard_member_replicas(
        receipt["org"], receipt["spaceId"], binding["aclId"],
        expected_owner=binding["spaceOwner"], operation_id=receipt["operationId"],
    )
    add_left_org(service._home, receipt["org"])
    _agent_cells(service, receipt, finished=True)
    other_tailnets = other_tailnet_ids(service, exclude_org=receipt["org"])
    references = LocalReferences(other_tailnet_ids=other_tailnets)
    exclusive_root = (
        target.owns_network
        and bool(target.tailnet_id)
        and target.tailnet_id not in references.other_tailnet_ids
    )
    op = Op(
        operation_id=receipt["operationId"],
        deadline=service._membership_deadline("tailnet-forget"),
    )

    def _run_detach_and_forget():
        rebuild = getattr(service, "_detach_zenoh", None)
        if callable(rebuild):
            rebuild(target.tailnet_id)
        service._prepare_tailnet()
        return service._tailnet_port().leave(
            target,
            "local",
            references,
            op,
            clear_local_state=True,
        )

    runner = getattr(service, "_run_detach", None)
    try:
        if exclusive_root:
            detached = (
                runner(_run_detach_and_forget, tailnetId=target.tailnet_id)
                if callable(runner)
                else _run_detach_and_forget()
            )
        else:
            detached = service._tailnet_port().leave(
                target,
                "local",
                references,
                op,
                clear_local_state=True,
            )
    except TailnetError as error:
        raise OrgNetworkError(error.code, str(error), error.details) from error
    if receipt.get("tailnetUnchanged") != detached.tailnet_unchanged:
        updated = {**receipt, "tailnetUnchanged": detached.tailnet_unchanged}
        _save(path, {**operation, "receipt": updated})


def complete_leave(service: Any, org: str, operation_id: str) -> dict[str, Any]:
    """Record a settled departure as complete."""
    path, operation = _pending(service, org, operation_id)
    receipt = operation["receipt"]
    binding = operation["binding"]
    if receipt["phase"] == "complete":
        return receipt
    if receipt["phase"] != "orgfs-pending":
        _stale()
    add_left_org(service._home, receipt["org"])
    if receipt.get("tailnetUnchanged") is True:
        target = _leave_target_from_operation(service, receipt, binding)
        other_tailnets = other_tailnet_ids(service, exclude_org=receipt["org"])
        service._tailnet_port().clear_local_redemption(
            target,
            LocalReferences(other_tailnet_ids=other_tailnets),
        )
    receipt = {**receipt, "phase": "complete"}
    _save(path, {**operation, "receipt": receipt})
    return receipt


def committed_account_leave(home: Path, org: str, owner: str, node_id: str) -> str | None:
    """Return the directory UUID of a completed, positively recorded human departure."""

    try:
        saved = _load(_path(home, org))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict):
        return None
    receipt, binding = saved.get("receipt"), saved.get("binding")
    if not isinstance(receipt, dict) or not isinstance(binding, dict):
        return None
    space_id = receipt.get("spaceId")
    if (
        receipt.get("phase") == "complete" and receipt.get("owner") == owner
        and receipt.get("org") == org and binding.get("nodeId") == node_id
        and binding.get("requestCommitted") is True and binding.get("memberAddedAt")
        and isinstance(space_id, str)
    ):
        return space_id
    return None


def leave_org(
    service: Any, org: str, *, confirmed: bool, operation_id: str | None,
    device_ids: list[str] | None,
) -> dict[str, Any]:
    """Preview or confirm and settle a departure in one call."""
    receipt = prepare_leave(
        service, org, confirmed=confirmed, operation_id=operation_id, device_ids=device_ids,
    )
    if receipt.get("phase") != "orgfs-pending":
        return receipt
    settle_leave(service, org, receipt["operationId"])
    return complete_leave(service, org, receipt["operationId"])


def prepare_leave(
    service: Any, org: str, *, confirmed: bool, operation_id: str | None,
    device_ids: list[str] | None,
) -> dict[str, Any]:
    """Preview, or persist a confirmed departure as pending."""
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
            return previous

    service._require_allows(org=org, action=ACTION_LEAVE, resource=RESOURCE_ORG_SELF)
    space = service._require_space(org)
    departed = depart_deleted_org(service, org, space)
    if departed is not None:
        return departed
    require_bound_org_cell(service, org, space.space_id)
    if confirmed and (previous.get("phase") != "pending-confirmation" or not matches):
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
        return operation["receipt"]
    if unchanged:
        return previous
    receipt.update(operationId=uuid.uuid4().hex, phase="pending-confirmation", confirmed=False)
    _save(path, {"receipt": receipt, "binding": binding})
    return receipt
