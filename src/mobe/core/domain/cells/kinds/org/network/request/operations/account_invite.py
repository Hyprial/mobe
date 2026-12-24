"""Issue account invitations without publishing an address or changing the request policy."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors
from ..address import OrgAddressV2, validate_issuer, validate_mailbox_id, validate_org_name
from ..invitations import AccountInvitation, MAX_AGE_MS, register_invitation
from ..invitations.ledger import InvitationLedgerFull
from ..invitations.polling import accepts_invitations
from ..invitations.upkeep import INVITE_PREFIX, still_usable
from ..policy import (
    RequestPolicyPlan, _live_authority_key, _require_ports, _resolve_deployed_issuer, mailbox_failure,
    notify_request_policy_enabled, obtain_mailbox, policy_operation_lock, replace_mailbox,
)
from ..store import MailboxStoreError, mailbox_space_lock
from ..worker import _app_account_generation, _is_authenticated_generation, _local_owner_matches


def _require_answering_owner(app: Any, service: Any, org: str) -> None:
    """Only the owner's daemon answers these requests; an appointed member's link would never be answered."""

    if not _local_owner_matches(app, service._require_space(org).owner):
        raise DaemonRequestError(
            "ORG_ACTION_NOT_AUTHORIZED", "Only the organization's owner can create invitations. Ask the owner for one.",
        )


def _require_invitable_directory(service: Any, plan: RequestPolicyPlan) -> None:
    if not accepts_invitations(service._fs, plan.space_id):
        raise DaemonRequestError("ORG_ACTION_NOT_AUTHORIZED", "Organization is not active.")


def _private_address(service: Any, plan: RequestPolicyPlan) -> OrgAddressV2:
    ports = _require_ports(service)
    issuer = _resolve_deployed_issuer(service, ports)
    pin = _live_authority_key(service, plan)
    local_id = INVITE_PREFIX + plan.space_id
    mailbox_id = obtain_mailbox(service, ports, local_id, issuer)
    if mailbox_id is None:
        created = replace_mailbox(service, ports, local_id)
        if validate_issuer(created.issuer) != issuer:
            raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "Mailbox issuer changed.")
        mailbox_id = validate_mailbox_id(created.mailbox_id)
    if mailbox_id == plan.mailbox_id:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Invitation mailbox unavailable.")
    return OrgAddressV2(plan.space_id, issuer, mailbox_id, pin)


def _mint(app: Any, service: Any, plan: RequestPolicyPlan, address: OrgAddressV2) -> dict[str, str] | None:
    """Record and return an invitation, or None when the mailbox was released in the meantime."""

    if _live_authority_key(service, plan) != address.authority_server_public:
        raise DaemonRequestError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, "Invitation authority changed.")
    acl_id = service._require_acl_space(plan.org).space_id
    with mailbox_space_lock(service._home, plan.space_id):
        now = int(service._now().timestamp() * 1000)
        expiry = now + min(MAX_AGE_MS, int(service._invite_ttl_seconds * 1000))
        ticket = AccountInvitation.create(address, expiry)
        if not still_usable(service._home, _require_ports(service), address.mailbox_id):
            return None
        register_invitation(service._home, ticket, tailnet_id=plan.tailnet_id, now_ms=now)
    notify = getattr(app, "_on_org_invitation_issued", None)
    if callable(notify):
        notify(plan.org, plan.space_id, address.mailbox_id, now)
    else:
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
            _require_answering_owner(app, service, org)
            _require_invitable_directory(service, plan)
            for _ in range(2):
                address = _private_address(service, plan)
                with actors.use_org(org) as actor:
                    current = actor.org_request_policy_prepare(True)
                if current != plan or generation() != initial:
                    raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "Invitation context changed.")
                _require_invitable_directory(service, plan)
                minted = _mint(app, service, plan, address)
                if minted is not None:
                    return minted
            raise MailboxStoreError("invitation mailbox released twice")
    except DaemonRequestError:
        raise
    except InvitationLedgerFull as error:
        raise DaemonRequestError(
            ipc_errors.RATE_LIMITED, "This organization has too many unexpired invitations. Wait for one to expire.",
            {"retryAfterMs": max(1000, error.retry_after_ms)},
        ) from None
    except (ipc.OrgFsError, ipc.OrgNetworkError, ipc.ForwardingSidecarError) as error:
        raise ipc._translate(error) from error
    except Exception as error:  # noqa: BLE001
        raise ipc._translate(mailbox_failure(app._log, "invite", error)) from None
    finally:
        actors.prune_if_unowned(org)
