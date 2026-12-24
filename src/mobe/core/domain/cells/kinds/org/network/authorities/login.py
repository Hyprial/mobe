# Decision record (switch-off replica activation, 2026-12-24):
# - With acceptRequests off, an existing replica needs no request mailbox to
#   activate. Once authority reconciliation succeeded, no failure of the
#   mailbox or its published address fails the activation: creation, server key,
#   mailbox reference and registry address are logged and left for later.
#   An identity conflict and a changed login still raise, and so do the policy
#   update and reconciliation themselves. Background backfill retries the
#   mailbox of an organization that has published none, and mailbox upkeep
#   publishes the address of one that has.
# - Activating an existing replica takes over the published mailbox on purpose:
#   this device was just made an authority and answers for the account from now
#   on. The commit still compares the mailbox it started from, so one published
#   meanwhile by another device stays, and our address is not registered then.
#   The policy lock covers the replacement, as for every other one.
"""Use the authenticated creator session to publish this device's v2 mailbox."""

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
import time

from mobe.core.runtime.ports import AuthoritySeed, Op, Scope, TailnetError
from mobe.identity import OrgRegistryError, directory_owner_principal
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
    planned_mailbox,
    policy_operation_lock,
    read_accept_requests,
    record_mailbox,
    settle_published_mailbox,
)

_IDENTITY_CODES = frozenset({ipc_errors.IDENTITY_CONFLICT, "PRINCIPAL_MISMATCH", "NOT_LOGGED_IN"})


@dataclass(frozen=True)
class WaitingAuthority:
    org: str
    address: OrgAddressV2
    principal: object
    started_at_ms: int | None = None
    previous_address: str | None = None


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
        try:
            with nullcontext() if replica is None else policy_operation_lock(Path(service._home), org):
                ref, readable = (None, True) if replica is None else planned_mailbox(service._fs, root)
                plan = RequestPolicyPlan(org, root, root, "active", None, *(ref or (None, None)), "ensure", readable)
                issuer, mailbox = execute_mailbox_create(service, plan)
                address = OrgAddressV2(root, issuer, mailbox, authority_server_public(service, root))
                if admission.principal() != principal:
                    raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "The login changed.")
                if replica is None:
                    record_mailbox(service, org, root, issuer, mailbox)
                    pending = waiting(app).get(root)
                    if pending is None or (pending.address, pending.principal) != (address, principal):
                        ours = {encode_address_v2(address)} | (
                            {encode_address_v2(pending.address)} if pending is not None else set()
                        )
                        pending = WaitingAuthority(
                            org, address, principal, started_at_ms=int(time.time() * 1000),
                            previous_address=(
                                record.join_address if record.join_address not in ours
                                else getattr(pending, "previous_address", None)
                            ),
                        )
                    app._org_waiting_authorities = {**waiting(app), root: pending}
                elif commit_request_policy_set(
                    service, org, None, issuer=issuer, mailbox_id=mailbox, plan=plan,
                ) is None:
                    getattr(app, "_public_addresses", {}).pop(org, None)
                    app._log("info", "org", "org.authority.active", orgId=root, waitingForSync=False)
                    return True
                else:
                    settle_published_mailbox(service, org, root, issuer, mailbox)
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
        except (TailnetError, OrgNetworkError, OrgRegistryError) as error:
            if (
                replica is None
                or error.code in _IDENTITY_CODES
                or read_accept_requests(service._fs, root)
            ):
                raise
            if admission.principal() != principal:
                raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "The login changed.") from None
            getattr(app, "_public_addresses", {}).pop(org, None)
            app._log("info", "org", "org.authority.mailbox_later", orgId=root, code=error.code)
            return True
    except (TailnetError, OrgNetworkError) as error:
        raise DaemonRequestError(error.code, str(error)) from error
