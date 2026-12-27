"""Root organization authority policy and owner changes in the ACL space."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
import json
from typing import Any

from mobe.identity import directory_owner_principal
from mobe.kernel import ipc_errors

from ..binding import OrgFsError

PATH = "policy/authorities.json"
AUTO = "same-account-auto"
GRANT = "owner-grant"
POLICIES = (AUTO, GRANT)
ACCOUNT_RECORDED = "mobe-account:v1:recorded"


def template_policy(template: str) -> str:
    templates = json.loads(files(__package__).joinpath("templates.json").read_text("utf-8"))
    policy = templates[template]["policy"]
    if policy not in POLICIES:
        raise ValueError("Invalid organization template authority policy")
    return policy


@dataclass(frozen=True)
class AuthorityPolicy:
    policy: str
    authorities: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"policy": self.policy, "authorities": list(self.authorities)}

    def encode(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))


def read_policy(fs, acl_id: str) -> tuple[AuthorityPolicy, str]:
    from ..service import OrgNetworkError

    content, version = fs.read_text(acl_id, PATH)
    try:
        data = json.loads(content)
        if not isinstance(data, dict) or set(data) != {"policy", "authorities"} or data["policy"] not in POLICIES:
            raise ValueError
        ids = data["authorities"]
        if not isinstance(ids, list) or not ids or not all(
            isinstance(item, str) and item and item.strip() == item for item in ids
        ) or len(ids) != len(set(ids)):
            raise ValueError
        return AuthorityPolicy(data["policy"], tuple(sorted(ids))), version
    except ValueError as exc:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", "Invalid authority document.") from exc


def install_policy(fs, acl_id: str, template: str, device: str) -> None:
    try:
        read_policy(fs, acl_id)
    except OrgFsError as error:
        if error.code != "unknown-doc":
            raise
        initial = AuthorityPolicy(template_policy(template), (device,))
        fs.write_text(acl_id, PATH, initial.encode(), create_only=True)


def update_policy(
    fs, acl_id: str, *, policy: str | None = None, add: str | None = None, remove: str | None = None,
) -> AuthorityPolicy:
    from ..service import OrgNetworkError

    if (policy is not None and policy not in POLICIES) or (add is not None and add == remove):
        raise OrgNetworkError(ipc_errors.INVALID_ARGUMENT, "Invalid authority policy change.")
    for attempt in range(3):
        current, version = read_policy(fs, acl_id)
        devices = set(current.authorities)
        if add is not None:
            devices.add(add)
        if remove is not None:
            devices.discard(remove)
        if not devices:
            raise OrgNetworkError("LAST_AUTHORITY_REFUSED", "Appoint another authority first.")
        updated = AuthorityPolicy(policy or current.policy, tuple(sorted(devices)))
        if updated == current:
            return current
        try:
            fs.write_text(acl_id, PATH, updated.encode(), expect_version=version)
            return updated
        except OrgFsError as error:
            if error.code != "stale-write" or attempt == 2:
                raise
    raise OrgNetworkError("REVISION_CONFLICT", "Authority document changed.")


def configure(service, org: str, *, policy=None, add=None, remove=None) -> dict[str, Any]:
    from ..service import OrgNetworkError

    directory = service._require_space(org)
    if (
        directory_owner_principal(directory.owner) != directory_owner_principal(service._owner)
        or service._org_state(org) != "active"
    ):
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", "Only the active root owner may appoint authorities.")
    target = service._resolve_membership_target(org, space_id=directory.space_id)
    if not target.owns_network:
        raise OrgNetworkError("ORG_ACTION_NOT_AUTHORIZED", "Manage authorities on the root organization.")
    if add is not None:
        table = service._tailnet_status(target).tailnet(directory.space_id)
        if table is None or table.closed or not any(
            row.device_id == add and row.state == "active" for row in table.members
        ):
            raise OrgNetworkError("DEVICE_NOT_FOUND", "The new authority must be an active member device.")
    acl = service._require_acl_space(org)
    from ..preview import changing

    with changing(service, directory.space_id):
        return update_policy(service._fs, acl.space_id, policy=policy, add=add, remove=remove).to_dict()


def project(service, org: str) -> None:
    """Pass a root's effective authority list down to the local sidecar."""
    from mobe.core.runtime.ports import TailnetError

    from ..service import OrgNetworkError

    target = service._resolve_membership_target(org)
    if not target.owns_network or service._org_state(org) != "active":
        return
    acl_id = service._require_acl_space(org).space_id
    try:
        desired, _ = read_policy(service._fs, acl_id)
    except OrgFsError as error:
        if error.code == "unknown-doc":
            return
        raise
    current = service._tailnet_status(target).tailnet(target.tailnet_id)
    if current and not current.closed and current.authority_device_ids != desired.authorities:
        try:
            service._tailnet_port().set_authorities(target, desired.authorities)
        except TailnetError as error:
            raise OrgNetworkError(error.code, str(error), error.details) from error
