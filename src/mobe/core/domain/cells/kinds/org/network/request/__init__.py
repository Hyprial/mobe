# Decision record (P2 BetterAuth mailbox package facade, 2026-12-09):
# - Keeps top-level imports restricted to stdlib, ``mobe.identity``,
#   ``mobe.kernel`` and sibling request submodules so ``org.interface`` can
#   re-export IPC handlers and ports without pulling edge/app dependencies.
# - ``ipc_org_request_policy_set`` serializes prepare-execute-commit per org
#   under ``policy_operation_lock`` outside actor turns so sidecar authority
#   checks, private credential lookups, ``create_mailbox`` / ``close_mailbox``,
#   and worker notifications never run inside an ``OrgCellActor`` turn and
#   concurrent enables/closes cannot race.
"""Public facade for BetterAuth org-join mailbox policy, address, and worker."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

from .address import (
    ADDRESS_SCHEME,
    OrgAddress,
    decode_address,
    encode_address,
    validate_issuer,
    validate_mailbox_id,
    validate_nodekey,
    validate_org_name,
)
from .issuer import (
    OrgCredentialIssuer,
    SidecarMailboxPort,
    build_org_credential_issuer,
    issue_bound_credential,
)
from .policy import (
    RequestPolicyPlan,
    authority_server_public,
    commit_request_policy_set,
    execute_mailbox_close,
    execute_mailbox_create,
    notify_request_policy_enabled,
    org_accept_requests,
    org_address,
    policy_operation_lock,
    prepare_request_policy_set,
    read_accept_requests,
    read_request_mailbox_ref,
    set_request_policy,
)
from .ports import (
    DEFAULT_CLOCK_SKEW_MS,
    DEFAULT_MAX_APPROVALS_PER_24H,
    AdmissionPrecheckPort,
    CredentialIssuerPort,
    IssuedCredentialReply,
    MailboxClosed,
    MailboxCreated,
    MailboxReplyReceipt,
    MailboxReplyTerminal,
    MailboxRequestInvalid,
    MailboxRequestItem,
    MailboxRequestPage,
    MailboxRequestReceipt,
    MailboxRequestView,
    MailboxVerifierUnavailable,
    OrgRequestMailboxPort,
    RequestMailboxPorts,
    RequestVerifierPort,
    VerifiedMailboxRequest,
)
from .store import (
    MailboxStoreError,
    check_24h_quota,
    deterministic_operation_id,
    mailbox_space_lock,
    read_issuance_state,
    read_private_mailbox,
    read_request_record,
    record_24h_approval,
    write_issuance_state,
    write_private_mailbox,
    write_request_record,
)
from .worker import (
    OrgRequestMailboxWorker,
    notify_org_request_policy_changed_for_app,
    process_org_mailbox_once,
    start_org_request_mailbox_worker_for_app,
    stop_org_request_mailbox_worker_for_app,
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


def ipc_org_address(app: Any, params: Any) -> dict[str, Any]:
    """``org.address``: read-only shareable address for ``params.org``."""

    from ..ipc import ForwardingSidecarError, InviteError, OrgFsError, OrgNetworkError
    from ..ipc import _request_service, _translate

    body = _require_exact_params(params, frozenset({"org"}), "org.address")
    org = _text_param(body, "org")
    try:
        return org_address(_request_service(app), org)
    except (OrgFsError, InviteError, OrgNetworkError, ForwardingSidecarError, ValueError) as error:
        raise _translate(error) from error


def ipc_org_request_policy_set(app: Any, params: Any) -> dict[str, Any]:
    """``org.request_policy.set``: serialized toggle with sidecar and port I/O outside actor turns."""

    from ..ipc import ForwardingSidecarError, InviteError, OrgFsError, OrgNetworkError
    from ..ipc import _org_actors, _request_service, _translate

    body = _require_exact_params(params, frozenset({"org", "accept"}), "org.request_policy.set")
    org = _text_param(body, "org")
    accept = _bool_param(body, "accept")
    actors = _org_actors(app)
    try:
        validate_org_name(org)
        service = _request_service(app)
        lock_home = Path(getattr(app, "mobe_home", None) or service._home)
        with policy_operation_lock(lock_home, org):
            with actors.use_org(org) as actor:
                plan = actor.org_request_policy_prepare(accept)
            if accept:
                issuer, mailbox_id = execute_mailbox_create(service, plan)
                with actors.use_org(org) as actor:
                    result = actor.org_request_policy_commit(
                        True, issuer=issuer, mailbox_id=mailbox_id
                    )
                notify_request_policy_enabled(service, plan.org, plan.space_id)
                return result
            execute_mailbox_close(service, plan)
            with actors.use_org(org) as actor:
                return actor.org_request_policy_commit(False)
    except (OrgFsError, InviteError, OrgNetworkError, ForwardingSidecarError, ValueError) as error:
        raise _translate(error) from error
    except Exception as error:  # noqa: BLE001
        raise _translate(error) from error
    finally:
        actors.prune_if_unowned(org)


__all__ = [
    "ADDRESS_SCHEME",
    "DEFAULT_CLOCK_SKEW_MS",
    "DEFAULT_MAX_APPROVALS_PER_24H",
    "AdmissionPrecheckPort",
    "CredentialIssuerPort",
    "IssuedCredentialReply",
    "MailboxClosed",
    "MailboxCreated",
    "MailboxReplyReceipt",
    "MailboxReplyTerminal",
    "MailboxRequestInvalid",
    "MailboxRequestItem",
    "MailboxRequestPage",
    "MailboxRequestReceipt",
    "MailboxRequestView",
    "MailboxStoreError",
    "MailboxVerifierUnavailable",
    "OrgAddress",
    "OrgCredentialIssuer",
    "OrgRequestMailboxPort",
    "OrgRequestMailboxWorker",
    "RequestMailboxPorts",
    "RequestPolicyPlan",
    "RequestVerifierPort",
    "SidecarMailboxPort",
    "VerifiedMailboxRequest",
    "authority_server_public",
    "build_org_credential_issuer",
    "check_24h_quota",
    "commit_request_policy_set",
    "decode_address",
    "deterministic_operation_id",
    "encode_address",
    "execute_mailbox_close",
    "execute_mailbox_create",
    "ipc_org_address",
    "ipc_org_request_policy_set",
    "issue_bound_credential",
    "mailbox_space_lock",
    "notify_org_request_policy_changed_for_app",
    "notify_request_policy_enabled",
    "org_accept_requests",
    "org_address",
    "policy_operation_lock",
    "prepare_request_policy_set",
    "process_org_mailbox_once",
    "read_accept_requests",
    "read_issuance_state",
    "read_private_mailbox",
    "read_request_mailbox_ref",
    "read_request_record",
    "record_24h_approval",
    "set_request_policy",
    "start_org_request_mailbox_worker_for_app",
    "stop_org_request_mailbox_worker_for_app",
    "validate_issuer",
    "validate_mailbox_id",
    "validate_nodekey",
    "validate_org_name",
    "write_issuance_state",
    "write_private_mailbox",
    "write_request_record",
]
