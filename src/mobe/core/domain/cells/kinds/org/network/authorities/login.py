"""Use the authenticated creator session to publish this device's v2 mailbox."""

from dataclasses import dataclass
import time

from mobe.core.runtime.ports import AuthoritySeed, Op, Scope, TailnetError
from mobe.identity import directory_owner_principal
from mobe.kernel import DaemonRequestError, ipc_errors

from . import AUTO, read_policy, template_policy, update_policy
from ..binding import OrgFsError
from ..create.metadata import org_key_for_space_id
from ..request.address import OrgAddressV2, encode_address_v2
from ..request.policy import (
    RequestPolicyPlan,
    authority_server_public,
    commit_request_policy_set,
    execute_mailbox_create,
    notify_request_policy_enabled,
    read_accept_requests,
)


@dataclass(frozen=True)
class WaitingAuthority:
    org: str
    address: OrgAddressV2
    principal: object
    started_at_ms: int | None = None


def waiting(app):
    return getattr(app, "_org_waiting_authorities", {})


def activate_authority(admission, registry, record, principal, replica) -> bool:
    from ..service import OrgNetworkError

    app = admission.app
    if (
        not record.creator or record.creator.removeprefix("u.") != principal.uid.removeprefix("u.")
        or app.user_issuer != principal.issuer or not getattr(app, "_request_mailbox_ports", None)
    ):
        return False
    root = record.org_id
    org = org_key_for_space_id(root)
    template = "default" if record.is_default_for_creator else "ordinary"
    if replica is None and template_policy(template) != AUTO:
        return False
    service = admission.authority_service()
    if replica is not None:
        if replica.name != org or replica.seat != "active":
            return False
        if not service._resolve_membership_target(org).owns_network:
            return False
        acl = service._require_acl_space(org)
        if directory_owner_principal(acl.owner) != directory_owner_principal(principal.owner):
            return False
        try:
            current, _ = read_policy(service._fs, acl.space_id)
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return False
            raise
        if current.policy != AUTO:
            return False
    if admission.principal() != principal:
        raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "The login changed.")
    service._prepare_tailnet()
    port = service._tailnet_port()
    target = port.bind(Scope(local_scope_id=root))
    try:
        if replica is None:
            port.create(target, AuthoritySeed(), Op(operation_id="create-" + root))
        else:
            update_policy(service._fs, acl.space_id, add=service._node_id)
            service.reconcile_authorities(org)
            if not read_accept_requests(service._fs, root):
                return True
        plan = RequestPolicyPlan(org, root, root, "active", True, None, None, "create")
        issuer, mailbox = execute_mailbox_create(service, plan)
        address = OrgAddressV2(root, issuer, mailbox, authority_server_public(service, root))
        if admission.principal() != principal:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "The login changed.")
        if replica is None:
            pending = waiting(app).get(root)
            if pending is None or (pending.address, pending.principal) != (address, principal):
                pending = WaitingAuthority(org, address, principal, started_at_ms=int(time.time() * 1000))
            app._org_waiting_authorities = {**waiting(app), root: pending}
        else:
            commit_request_policy_set(service, org, True, issuer=issuer, mailbox_id=mailbox)
        notify_request_policy_enabled(service, org, root)
        locator = encode_address_v2(address)
        if locator != record.join_address:
            if replica is not None and record.join_address:
                admission._previous_routes = {
                    **getattr(admission, "_previous_routes", {}), root: record.join_address,
                }
            registry.set_join_address(root, locator)
        app._log("info", "org", "org.authority.active", orgId=root, waitingForSync=replica is None)
        return True
    except (TailnetError, OrgNetworkError) as error:
        raise DaemonRequestError(error.code, str(error)) from error
