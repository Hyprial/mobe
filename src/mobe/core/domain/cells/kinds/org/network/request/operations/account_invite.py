"""Issue account invitations without publishing an address or changing the request policy."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mobe.identity import MailboxNotLoggedIn
from mobe.kernel import DaemonRequestError, ipc_errors
from ..address import OrgAddressV2, validate_issuer, validate_mailbox_id, validate_org_name
from ..invitations import AccountInvitation, MAX_AGE_MS, register_invitation
from ..invitations.polling import accepts_invitations
from ..policy import (
    RequestPolicyPlan, _lookup_recovered, _require_live_mailbox_authority, _require_ports,
    _resolve_deployed_issuer, authority_server_public, create_request_mailbox,
    notify_request_policy_enabled, policy_operation_lock,
)
from ..store import mailbox_space_lock
from ..worker import _app_account_generation, _is_authenticated_generation


def _require_invitable_directory(service: Any, plan: RequestPolicyPlan) -> None:
    if not accepts_invitations(service._fs, plan.space_id):
        raise DaemonRequestError("ORG_ACTION_NOT_AUTHORIZED", "Organization is not active.")


def _private_address(service: Any, plan: RequestPolicyPlan) -> OrgAddressV2:
    ports = _require_ports(service)
    issuer = _resolve_deployed_issuer(service, ports)
    _require_live_mailbox_authority(service, plan.org, plan.tailnet_id)
    pin = authority_server_public(service, plan.tailnet_id)
    local_id = "invite:" + plan.space_id
    mailbox_id = _lookup_recovered(ports, local_id, issuer)
    if mailbox_id is None:
        created = create_request_mailbox(ports, local_id)
        if validate_issuer(created.issuer) != issuer:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "Mailbox issuer changed.")
        mailbox_id = validate_mailbox_id(created.mailbox_id)
    if mailbox_id == plan.mailbox_id:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Invitation mailbox unavailable.")
    return OrgAddressV2(plan.space_id, issuer, mailbox_id, pin)


def _mint(service: Any, plan: RequestPolicyPlan, address: OrgAddressV2) -> dict[str, str]:
    _require_live_mailbox_authority(service, plan.org, plan.tailnet_id)
    if authority_server_public(service, plan.tailnet_id) != address.authority_server_public:
        raise DaemonRequestError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, "Invitation authority changed.")
    acl_id = service._require_acl_space(plan.org).space_id
    now = int(service._now().timestamp() * 1000)
    expiry = now + min(MAX_AGE_MS, int(service._invite_ttl_seconds * 1000))
    ticket = AccountInvitation.create(address, expiry)
    with mailbox_space_lock(service._home, plan.space_id):
        register_invitation(service._home, ticket, tailnet_id=plan.tailnet_id, now_ms=now)
    notify_request_policy_enabled(service, plan.org, plan.space_id)
    return {
        "org": plan.org, "spaceId": plan.space_id, "aclSpaceId": acl_id,
        "link": ticket.link, "deepLink": ticket.link, "command": f"mobe org join '{ticket.link}'",
        "invite": ticket.code, "expiresAt": datetime.fromtimestamp(expiry / 1000, UTC).isoformat().replace("+00:00", "Z"),
    }


def issue_for_account(app: Any, org: str) -> dict[str, str]:
    from ... import ipc

    actors = ipc._org_actors(app)
    try:
        validate_org_name(org)
        service = ipc._request_service(app)
        generation = _require_ports(service).account_generation or (lambda: _app_account_generation(app))
        initial = generation()
        if not _is_authenticated_generation(initial):
            raise DaemonRequestError(ipc_errors.IDENTITY_UNBOUND, "Sign in to create an invitation.")
        with policy_operation_lock(Path(service._home), org):
            with actors.use_org(org) as actor:
                plan = actor.org_request_policy_prepare(True)
            _require_invitable_directory(service, plan)
            address = _private_address(service, plan)
            with actors.use_org(org) as actor:
                current = actor.org_request_policy_prepare(True)
            if current != plan or generation() != initial:
                raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "Invitation context changed.")
            _require_invitable_directory(service, plan)
            return _mint(service, plan, address)
    except DaemonRequestError:
        raise
    except MailboxNotLoggedIn:
        raise DaemonRequestError(ipc_errors.IDENTITY_UNBOUND, "Sign in to create an invitation.") from None
    except (ipc.OrgFsError, ipc.OrgNetworkError, ipc.ForwardingSidecarError) as error:
        raise ipc._translate(error) from error
    except Exception:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Invitation service unavailable.") from None
    finally:
        actors.prune_if_unowned(org)
