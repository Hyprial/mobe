"""Daemon-bound org mailbox and registry operations for onboarding composition."""

from pathlib import Path
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors
from ...authorities.login import activate_authority, waiting
from ...lifecycle.registry import (
    committed_org_deletion,
    default_create_intent,
    left_organization_ids,
    local_organizations,
    mark_account_default,
    owned_organizations,
    registry_directory_id,
    validate_registry_locator,
)
from ...rename import ipc_org_rename
from ..address import validate_org_name
from ..invitations.upkeep import still_named
from ..issuer import build_org_credential_issuer
from ..ports import ScannedMailbox
from ..store import matches_invitation_issuance
from ..policy import (
    _require_authority_device, answers_elsewhere, execute_mailbox_create, org_address, org_mailbox_locator,
    policy_operation_lock, require_waiting_address, settle_commit,
)


def _require_exact_params(params: Any, expected: frozenset[str], method: str) -> dict[str, Any]:
    if not isinstance(params, dict) or set(params) != expected:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            f"{method} expects exact fields {sorted(expected)}",
        )
    return params


def _text_param(params: dict[str, Any], label: str) -> str:
    value = params.get(label)
    if not isinstance(value, str) or not value:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, f"{label} must be a non-empty string")
    return value


def _bool_param(params: dict[str, Any], label: str) -> bool:
    value = params.get(label)
    if type(value) is not bool:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, f"{label} must be a boolean")
    return value


def authority_service_for_app(app: Any):
    """Bind authority operations to this daemon's request service."""
    from ...ipc import _request_service

    return _request_service(app)


def ipc_checked_invite(app: Any, params, *, confirm: bool) -> dict[str, Any]:
    from ...ipc import ipc_checked_invite as checked

    return checked(app, params, confirm=confirm)


def ipc_org_authority_configure(app: Any, params: dict[str, Any]) -> dict[str, Any]:
    from ... import ipc

    org = _text_param(params, "org")
    if not any(field in params for field in ("add", "remove", "policy")):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Select a policy or a device.")
    try:
        result = ipc._request_service(app).configure_authorities(
            org, policy=params.get("policy"), add=params.get("add"), remove=params.get("remove"),
        )
        return {"org": org, **result}
    except (ipc.OrgFsError, ipc.OrgNetworkError, ipc.ForwardingSidecarError, ValueError) as error:
        raise ipc._translate(error) from error


def _waiting_payload(org: str, address: Any) -> dict[str, Any]:
    from ..address import encode_address_v2

    return {
        "org": org, "issuer": address.issuer, "mailboxId": address.mailbox_id,
        "authorityServerPublic": address.authority_server_public, "address": encode_address_v2(address),
    }


def ipc_org_address(app: Any, params: Any) -> dict[str, Any]:
    """``org.address``: read-only shareable address for ``params.org``."""
    from ... import ipc

    body = _require_exact_params(params, frozenset({"org"}), "org.address")
    org = _text_param(body, "org")
    try:
        for pending in waiting(app).values():
            if pending.org == org:
                require_waiting_address(ipc._request_service(app)._fs, pending.address.org_id, org)
                return _waiting_payload(org, pending.address)
        return org_address(ipc._request_service(app), org)
    except (ipc.OrgFsError, ipc.InviteError, ipc.OrgNetworkError, ipc.ForwardingSidecarError, ValueError) as error:
        raise ipc._translate(error) from error


def ipc_org_mailbox_locator(app: Any, org: str) -> dict[str, Any] | None:
    """The ungated mailbox locator to register for ``org``.

    None when no mailbox exists, or when another authority answers it: a locator
    names the key of the answering device, which only that device knows.
    """
    from ... import ipc

    try:
        for pending in waiting(app).values():
            if pending.org == org:
                return _waiting_payload(org, pending.address)
        service = ipc._request_service(app)
        payload = org_mailbox_locator(service, org)
        return None if payload is None or answers_elsewhere(service, payload) else payload
    except (ipc.OrgFsError, ipc.InviteError, ipc.OrgNetworkError, ipc.ForwardingSidecarError, ValueError) as error:
        raise ipc._translate(error) from error


def ipc_org_mailbox_ensure(
    app: Any, org: str, *, replacing: str | None = None, scanned: ScannedMailbox | None = None,
) -> dict[str, Any] | None:
    """Ensure ``org`` has an open request mailbox without changing ``acceptRequests``.

    None means that nothing was written: the published mailbox is no longer the
    one named by ``replacing`` or found by the backfill scan (``scanned``), or
    another device published one meanwhile.
    """
    from ... import ipc

    actors = ipc._org_actors(app)
    try:
        validate_org_name(org)
        service = ipc._request_service(app)
        lock_home = Path(getattr(app, "mobe_home", None) or service._home)
        with policy_operation_lock(lock_home, org):
            with actors.use_org(org) as actor:
                plan = actor.org_request_policy_prepare(None)
            if replacing is not None and plan.directory_readable and plan.mailbox_id != replacing:
                return None
            if scanned is not None and plan.directory_readable and plan.mailbox_id != scanned.mailbox_id:
                return None
            issuer, mailbox_id = execute_mailbox_create(service, plan)
            with actors.use_org(org) as actor:
                result = actor.org_request_policy_commit(
                    None, issuer=issuer, mailbox_id=mailbox_id, plan=plan
                )
            return settle_commit(service, plan, result, issuer, mailbox_id)
    except (ipc.OrgFsError, ipc.InviteError, ipc.OrgNetworkError, ipc.ForwardingSidecarError, ValueError) as error:
        raise ipc._translate(error) from error
    except Exception as error:  # noqa: BLE001
        raise ipc._translate(error) from error
    finally:
        actors.prune_if_unowned(org)


def ipc_org_request_policy_set(app: Any, params: Any, *, replacing: str | None = None) -> dict[str, Any] | None:
    """``org.request_policy.set``: serialized toggle with sidecar and port I/O outside actor turns.

    ``replacing`` names a public mailbox the issuer closed. The call then does
    nothing and returns None unless that mailbox is still the published one.
    """
    from ... import ipc

    body = _require_exact_params(params, frozenset({"org", "accept"}), "org.request_policy.set")
    org = _text_param(body, "org")
    accept = _bool_param(body, "accept")
    actors = ipc._org_actors(app)
    try:
        validate_org_name(org)
        service = ipc._request_service(app)
        lock_home = Path(getattr(app, "mobe_home", None) or service._home)
        with policy_operation_lock(lock_home, org):
            with actors.use_org(org) as actor:
                plan = actor.org_request_policy_prepare(accept)
            if replacing is not None and plan.directory_readable and plan.mailbox_id != replacing:
                return None
            if accept:
                issuer, mailbox_id = execute_mailbox_create(service, plan)
                with actors.use_org(org) as actor:
                    result = actor.org_request_policy_commit(
                        True, issuer=issuer, mailbox_id=mailbox_id, plan=plan
                    )
                return settle_commit(service, plan, result, issuer, mailbox_id)
            _require_authority_device(service, plan.org, plan.space_id)
            with actors.use_org(org) as actor:
                return actor.org_request_policy_commit(False)
    except (ipc.OrgFsError, ipc.InviteError, ipc.OrgNetworkError, ipc.ForwardingSidecarError, ValueError) as error:
        raise ipc._translate(error) from error
    except Exception as error:  # noqa: BLE001
        raise ipc._translate(error) from error
    finally:
        actors.prune_if_unowned(org)


def join_approved_request(app: Any, link: str, *, declared_errors: tuple[Any, ...] = ()) -> dict:
    """Join with the credential from an approved BetterAuth mailbox reply.

    ``declared_errors`` are those of the calling method: a failed join then
    carries only the fields that method declares, and keeps its code.
    """

    from ... import ipc

    link = ipc._required_string(link, "link")
    return ipc._join_with_errors(app, link, declared_errors=declared_errors)


def organization_root(app: Any, org: str, space_id: str) -> str:
    """The network id of ``org``: the id of its root organization."""

    from ... import ipc
    from ...create.sub_org import effective_tailnet_id

    service = ipc._request_service(app)
    return effective_tailnet_id(service._fs, service._home, org, space_id=space_id)


def org_credential_issuer_for_app(app: Any, *, seat_version=None):
    """The authority-side credential issuer bound to this daemon's org network service."""

    from ... import ipc

    return build_org_credential_issuer(
        app, service_factory=lambda: ipc._request_service(app), seat_version=seat_version,
    )


def claim_and_create_default_org(
    app: Any,
    org: str,
    *,
    registry_claim: Any | None = None,
    timeout: float | None = None,
    verified_default_org_id: str | None = None,
):
    """Run the off-turn default-organization UUID claim and ordinary root create."""

    from ... import ipc

    return ipc.claim_and_create_default_org(
        app,
        org,
        registry_claim=registry_claim,
        timeout=timeout,
        verified_default_org_id=verified_default_org_id,
    )


def ipc_org_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_create as handler

    return handler(*args, **kwargs)


def ipc_org_invite(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_invite as handler

    return handler(*args, **kwargs)


def ipc_org_join(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_join as handler

    return handler(*args, **kwargs)


def ipc_org_acl_ls(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_acl_ls as handler

    return handler(*args, **kwargs)


def ipc_org_acl_grant(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_acl_grant as handler

    return handler(*args, **kwargs)


def ipc_org_acl_revoke(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_acl_revoke as handler

    return handler(*args, **kwargs)


def ipc_org_network(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_network as handler

    return handler(*args, **kwargs)


def ipc_org_repair(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_repair as handler

    return handler(*args, **kwargs)


def ipc_org_leave(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_leave as handler

    return handler(*args, **kwargs)


def ipc_org_remove(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_remove as handler

    return handler(*args, **kwargs)


def ipc_org_delete(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ...ipc import ipc_org_delete as handler

    return handler(*args, **kwargs)


def org_context_for_app(*args: Any, **kwargs: Any):
    from ....membership.context import for_app

    return for_app(*args, **kwargs)


def run_membership_migration(app: Any) -> dict:
    from ....membership.migration.runtime import run

    return run(app)


__all__ = [
    "activate_authority",
    "authority_service_for_app",
    "claim_and_create_default_org",
    "committed_org_deletion",
    "default_create_intent",
    "ipc_checked_invite",
    "ipc_org_acl_grant",
    "ipc_org_acl_ls",
    "ipc_org_acl_revoke",
    "ipc_org_address",
    "ipc_org_authority_configure",
    "ipc_org_create",
    "ipc_org_delete",
    "ipc_org_invite",
    "ipc_org_join",
    "ipc_org_leave",
    "ipc_org_mailbox_ensure",
    "ipc_org_mailbox_locator",
    "ipc_org_network",
    "ipc_org_remove",
    "ipc_org_rename",
    "ipc_org_repair",
    "ipc_org_request_policy_set",
    "join_approved_request",
    "left_organization_ids",
    "local_organizations",
    "matches_invitation_issuance",
    "org_context_for_app",
    "org_credential_issuer_for_app",
    "organization_root",
    "registry_directory_id",
    "run_membership_migration",
    "still_named",
    "validate_registry_locator",
    "mark_account_default",
    "owned_organizations",
]
