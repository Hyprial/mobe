"""Read committed organization facts for the account's discovery index."""

from dataclasses import dataclass
from typing import Any, Literal

from mobe.core.runtime.ports import StorageError
from mobe.identity import org_from_space_name
from mobe.kernel import DaemonRequestError, canonical_user_uri, is_user_id_segment

from ..authorities import AUTO, read_policy
from ..binding import OrgFsError, resolve_org_acl_space, resolve_org_directory_space
from ..create.metadata import ACCOUNT_DEFAULT, default_org_names, read_account_default, read_org_name
from ..policy import roles_from_space
from ..request.store import MailboxStoreError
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


def local_organizations(app: Any, *, only: str | None = None) -> dict[str, LocalOrganization]:
    """Read directory and ACL replicas by immutable UUID, or just the one of ``only``."""

    from ..ipc import _request_service

    service = _request_service(app)
    fs = service._fs
    principal = canonical_user_uri(service._owner)
    left = set(read_left_orgs(service._home))
    result = {}
    for space in fs.spaces():
        name = org_from_space_name(space.name, space_id=space.space_id)
        if name is None or only not in (None, space.space_id):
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


@dataclass(frozen=True, slots=True)
class OwnedOrganization:
    name: str
    space_id: str
    created_at: str
    account_default: bool | None = None
    resembles_default: bool = False
    readable: bool = True


def owned_organizations(app: Any) -> dict[str, OwnedOrganization]:
    """Organizations of this account that its devices may register.

    One whose replica cannot be read yet is returned as not ``readable``.
    Removed seats and deleted organizations are left out.
    """

    from mobe.identity import directory_owner_principal, read_settings_username

    from ..ipc import _request_service

    service = _request_service(app)
    owner = directory_owner_principal(service._owner)
    names = default_org_names(read_settings_username(app.mobe_home))
    spaces = {space.space_id: space for space in service._fs.spaces()}
    result = {}
    for space_id, replica in local_organizations(app).items():
        space = spaces.get(space_id)
        if space is None or replica.seat == "removed" or directory_owner_principal(space.owner) != owner:
            continue
        if service._org_state(replica.name) == "deleted":
            continue
        item = OwnedOrganization(replica.name, space_id, space.created_at, readable=False)
        if replica.seat == "active":
            try:
                item = _read_owned(service, item, owner, names)
            except (StorageError, OSError, ValueError):
                pass
        result[space_id] = item
    return result


def _read_owned(service: Any, item: OwnedOrganization, owner: Any, names: frozenset[str]) -> OwnedOrganization:
    from mobe.identity import directory_owner_principal

    from ..create.sub_org import sub_org_binding

    fs = service._fs
    acl, _ = resolve_org_acl_space(fs, item.name)
    if acl is None or directory_owner_principal(acl.owner) != owner:
        return item
    is_root = sub_org_binding(fs, service._home, item.name, space_id=item.space_id)[0] is None
    marker = read_account_default(fs, item.space_id) if is_root else False
    resembles = marker is None and (read_org_name(fs, item.space_id) in names or _allows_account_devices(fs, acl))
    return OwnedOrganization(item.name, item.space_id, item.created_at, marker, resembles)


def _allows_account_devices(fs: Any, acl: Any) -> bool:
    from ..service import OrgNetworkError

    try:
        return read_policy(fs, acl.space_id)[0].policy == AUTO
    except (OrgFsError, OrgNetworkError):
        return False


def mark_account_default(app: Any, space_id: str, value: bool) -> None:
    """Record in the replicated metadata whether the organization is its owner's default."""

    from ..ipc import _request_service

    _request_service(app)._fs.update_space_meta(space_id, {ACCOUNT_DEFAULT: value})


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
    """Pin the account of a live human seat before the removal commits."""
    from mobe.core.domain.cells.kinds.org.cell_actor.sync import lookup_owner_org_cell

    lifecycle = registry_lifecycle(app)
    if lifecycle is None or not lifecycle.enabled:
        return None
    owner = user.removeprefix("user:")
    principal = canonical_user_uri(owner)
    fs = app._require_orgfs_runtime().facade
    directory, _ = resolve_org_directory_space(fs, org)
    acl, _ = resolve_org_acl_space(fs, org)
    if directory is None or acl is None or principal == directory.owner:
        return None

    def added_at(space):
        rows = [r for r in fs.read_space_members(space.space_id).rows if r.principal == principal and not r.removed_at]
        return rows[0].added_at if len(rows) == 1 and rows[0].added_by == space.owner else None

    direct, access = added_at(directory), added_at(acl)
    if not direct or not access:
        return None
    space_id = directory.space_id
    cell = lookup_owner_org_cell(app, org=org, space_id=space_id)
    if cell is not None and cell.param("org.directorySpace") == space_id:
        entries = cell.param("org.members") or {}
        matches = [
            ref for ref, entry in entries.items()
            if isinstance(ref, str) and is_user_id_segment(ref) and isinstance(entry, dict)
            and entry.get("username") == owner
            and any(str(member.ref) == ref and member.role != "owner" for member in cell.members)
        ]
        if matches:
            return (space_id, matches[0].removeprefix("u.")) if len(matches) == 1 else None
    try:
        subject = lifecycle.removal_subject(owner, {
            "spaceId": space_id, "aclSpaceId": acl.space_id, "principal": principal,
            "dirAddedAt": direct, "aclAddedAt": access,
        })
    except MailboxStoreError:
        return None
    if subject:
        ref = subject if is_user_id_segment(subject) else f"u.{subject}"
        if is_user_id_segment(ref):
            return space_id, ref.removeprefix("u.")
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
