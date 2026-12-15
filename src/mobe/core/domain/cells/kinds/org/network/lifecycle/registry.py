"""Read committed organization facts for the account's discovery index."""

from dataclasses import dataclass
from typing import Any, Literal

from mobe.core.runtime.ports import StorageError
from mobe.identity import org_from_space_name
from mobe.kernel import DaemonRequestError, canonical_user_uri, is_user_id_segment

from ..binding import resolve_org_acl_space, resolve_org_directory_space
from ..policy import roles_from_space
from ..state import org_create_intent, read_left_orgs
from .deletion import committed_org_deletion
from .leave import committed_account_leave

SeatState = Literal["active", "removed", "unknown"]


@dataclass(frozen=True, slots=True)
class LocalOrganization:
    name: str
    space_id: str
    seat: SeatState
    attached: bool = False


def local_organizations(app: Any) -> dict[str, LocalOrganization]:
    """Read directory and ACL replicas by immutable UUID."""

    from ..ipc import _request_service

    service = _request_service(app)
    fs = service._fs
    principal = canonical_user_uri(service._owner)
    left = set(read_left_orgs(service._home))
    result = {}
    for space in fs.spaces():
        name = org_from_space_name(space.name, space_id=space.space_id)
        if name is None:
            continue
        try:
            directory, _ = resolve_org_directory_space(fs, name)
            if directory is None or directory.space_id != space.space_id:
                continue
            seat = _seat(service, name, space, principal)
            attached = (
                seat == "active" and name not in left
                and any(
                    device.owner == service._owner and device.device_id == service._node_id
                    for device in service._store.list_devices(name)
                )
            )
        except (StorageError, OSError, ValueError):
            seat, attached = "unknown", False
        result[space.space_id] = LocalOrganization(name, space.space_id, seat, attached)
    return result


def _seat(service, name, space, principal) -> SeatState:
    fs = service._fs
    acl, _ = resolve_org_acl_space(fs, name)
    if acl is None:
        return "unknown"
    directory = fs.read_space_members(space.space_id)
    access = fs.read_space_members(acl.space_id)
    dir_row = next((row for row in directory.rows if row.principal == principal), None)
    acl_row = next((row for row in access.rows if row.principal == principal), None)
    if dir_row and acl_row and dir_row.removed_at and acl_row.removed_at:
        if dir_row.added_by == directory.owner and acl_row.added_by == access.owner:
            return "removed"
    if service._org_state(name) not in {"active", "legacy-active"}:
        return "unknown"
    if directory.owner == principal and access.owner == principal:
        return "active"
    if (
        dir_row and acl_row and not dir_row.removed_at and not acl_row.removed_at
        and dir_row.added_by == directory.owner and acl_row.added_by == access.owner
        and service._owner in roles_from_space(fs, space.space_id, space.owner, member_modes=("rw", "ro"))
    ):
        return "active"
    return "unknown"


def default_create_intent(app: Any, name: str, org_id: str) -> bool:
    intent = org_create_intent(app.mobe_home, name)
    return bool(
        intent and intent.get("claimOp") == "default"
        and intent.get("directorySpaceId") == org_id and intent.get("owner") == app.owner
        and intent.get("nodeId") == app.node_id
    )


def left_organization_ids(app: Any) -> set[str]:
    return {
        space_id for org in read_left_orgs(app.mobe_home)
        if (space_id := committed_account_leave(app.mobe_home, org, app.owner, app.node_id)) is not None
    }


def registry_lifecycle(app: Any) -> Any:
    admission = getattr(app, "org_request_admission", None)
    return getattr(admission, "registry_lifecycle", None)


def org_registry_changed(app: Any, action: str, result: dict, **fields: Any) -> None:
    lifecycle = registry_lifecycle(app)
    if lifecycle is None:
        return
    if action == "join" and not any(
        step.get("kind") == "join-org" and step.get("ok") is True
        for step in result.get("steps", ())
    ):
        return
    lifecycle.changed(action, result, **fields)


def removed_human_uid(app: Any, org: str, user: str) -> tuple[str, str] | None:
    """Resolve a unique verified human account from the existing authority Cell."""

    from mobe.core.domain.cells.kinds.org.cell_actor.sync import lookup_owner_org_cell

    if registry_lifecycle(app) is None:
        return None
    cell = lookup_owner_org_cell(app, org=org)
    if cell is None:
        return None
    target = user.removeprefix("user:")
    entries = cell.param("org.members") or {}
    matches = [
        ref for ref, entry in entries.items()
        if isinstance(ref, str) and is_user_id_segment(ref) and isinstance(entry, dict) and entry.get("username") == target
        and any(str(member.ref) == ref and member.role != "owner" for member in cell.members)
    ]
    space_id = cell.param("org.directorySpace")
    if len(matches) == 1 and isinstance(space_id, str):
        return space_id, matches[0].removeprefix("u.")
    return None


def validate_registry_locator(locator: str, org_id: str, issuer: str) -> None:
    from ..request.address import decode_address_v2

    address = decode_address_v2(locator)
    if address.org_id != org_id or address.issuer != issuer:
        raise ValueError("locator does not match the registry UUID and issuer")


def registry_directory_id(app: Any, org: str) -> str | None:
    from ..ipc import _request_service

    space, _ = resolve_org_directory_space(_request_service(app)._fs, org)
    return None if space is None else space.space_id


def registry_teardown_failed(app: Any, org: str, params: dict) -> None:
    """Clear a published locator if confirmed teardown stopped after the tombstone."""

    operation_id = params.get("operationId")
    if registry_lifecycle(app) is None or params.get("confirmed") is not True or not isinstance(operation_id, str):
        return
    result = committed_org_deletion(app.mobe_home, org, operation_id=operation_id)
    if result is None:
        return
    try:
        org_registry_changed(app, "delete", result)
    except DaemonRequestError as error:
        app._log("warn", "org", "org.delete.registry_failed", code=error.code)
