"""Org kind public face for consumers outside the org domain.

Decisions recorded here instead of inline:

* Opened for the org-join proof port (port v2.2): the app-side principal
  readers and the authority-side redemption entry take the verifier, its
  typed errors and ``VerifiedPrincipal`` from here instead of reaching into
  ``network.join.proof``.
* Step 2 of the org-join mint adds the member-side check
  ``verify_minted_org_join_proof`` (no ``iat`` judgement) and
  ``CLIENT_AUDIENCE``, the client the member requests the token as.
* P2 BetterAuth mailbox (2026-12-09): public address codec, injected ports,
  policy helpers and worker lifecycle hooks are exposed through this face
  from ``network.request``.  The ``org.address`` / ``org.request_policy.set``
  handlers, ``join_approved_request`` and the app-bound credential issuer
  live in the ``network.request.operations`` face: this
  face is imported by the user credential mint on the agent_sdk launch
  policy's import chain, which must not reach ``network.ipc`` and the
  edge adapters behind it.
* Registry discovery and lifecycle helpers also use the daemon-bound operations
  face. They depend on organization actor and application composition.
"""

from collections.abc import Callable, Mapping
from typing import Any

from . import signed_roster
from .document import parse_document, serialize_document
from .impl import AdmissionSeats
from .network.authorities import first_authority
from .network.create import (
    CreateClaimPlan,
    DefaultOrgClaimOutcome,
    create_default_org,
    org_create_intent,
    org_key_for_space_id,
    read_org_name,
    validate_name,
)
from .network.directory import OrgFsDirectoryStore, owner_devices_for_app
from .network.join.proof import (
    CLIENT_AUDIENCE,
    IAT_CLOCK_SKEW_S,
    IAT_MAX_AGE_S,
    MAX_TOKEN_BYTES,
    IssuerUnavailable,
    KeysProvider,
    NotLoggedIn,
    OrgJoinProofError,
    PrincipalMismatch,
    ProofConsumed,
    ProofExpired,
    ProofInvalid,
    VerifiedPrincipal,
    verify_minted_org_join_proof,
    verify_org_join_proof,
)
from .network.member_agents.exclusions import OrgAgentExclusionStore
from .network.preview import matches_projection
from .network.request import (
    ADDRESS_V2_SCHEME,
    AdmissionPrecheckPort,
    CredentialIssuerPort,
    IssuedCredentialReply,
    MailboxCapacityReached,
    MailboxClosed,
    MailboxCreated,
    MailboxCreationThrottled,
    MailboxReplyReceipt,
    MailboxRequestInvalid,
    MailboxRequestItem,
    MailboxRequestPage,
    MailboxRequestReceipt,
    MailboxRequestView,
    MailboxStoreError,
    MailboxVerifierUnavailable,
    OrgAddressV2,
    OrgCredentialIssuer,
    OrgRequestMailboxPort,
    OrgRequestMailboxWorker,
    RequestMailboxPorts,
    RequestVerifierPort,
    VerifiedMailboxRequest,
    build_org_credential_issuer,
    decode_address_v2,
    encode_address_v2,
    existing_seat_issuances,
    mailbox_space_lock,
    matches_invitation_issuance,
    read_issuance_state,
    notify_org_request_policy_changed_for_app,
    org_accept_requests,
    org_address,
    process_org_mailbox_once,
    read_accept_requests,
    set_request_policy,
    start_org_request_mailbox_worker_for_app,
    stop_org_request_mailbox_worker_for_app,
)
from .network.lifecycle import has_deleted_org_document
from .network.tailnet.seat_fence import withdraw_seat_grants
from .orgfs_migration import read_org_fetch_source

from .network.request.requester import (
    CallBudget, MailboxRequester, call_budget_seconds, step_caps,
)


__all__ = [
    "agent_org_listing",
    "OrgAgentExclusionStore",
    "OrgFsDirectoryStore",
    "read_org_fetch_source",
    "has_deleted_org_document",
    "AdmissionSeats",
    "CallBudget",
    "CreateClaimPlan",
    "DefaultOrgClaimOutcome",
    "MailboxRequester",
    "call_budget_seconds",
    "create_default_org",
    "first_authority",
    "org_create_intent",
    "org_key_for_space_id",
    "read_org_name",
    "owner_devices",
    "validate_name",
    "step_caps",
    "ADDRESS_V2_SCHEME",
    "AdmissionPrecheckPort",
    "CLIENT_AUDIENCE",
    "CredentialIssuerPort",
    "IAT_CLOCK_SKEW_S",
    "IAT_MAX_AGE_S",
    "IssuedCredentialReply",
    "IssuerUnavailable",
    "KeysProvider",
    "MAX_TOKEN_BYTES",
    "MailboxCapacityReached",
    "MailboxClosed",
    "MailboxCreated",
    "MailboxCreationThrottled",
    "MailboxReplyReceipt",
    "MailboxRequestInvalid",
    "MailboxRequestItem",
    "MailboxRequestPage",
    "MailboxRequestReceipt",
    "MailboxRequestView",
    "MailboxStoreError",
    "MailboxVerifierUnavailable",
    "NotLoggedIn",
    "OrgAddressV2",
    "OrgCredentialIssuer",
    "OrgJoinProofError",
    "OrgRequestMailboxPort",
    "OrgRequestMailboxWorker",
    "PrincipalMismatch",
    "ProofConsumed",
    "ProofExpired",
    "ProofInvalid",
    "RequestMailboxPorts",
    "RequestVerifierPort",
    "VerifiedMailboxRequest",
    "VerifiedPrincipal",
    "build_org_credential_issuer",
    "decode_address_v2",
    "encode_address_v2",
    "existing_seat_issuances",
    "mailbox_space_lock",
    "matches_invitation_issuance",
    "matches_projection",
    "read_issuance_state",
    "withdraw_seat_grants",
    "notify_org_request_policy_changed_for_app",
    "org_accept_requests",
    "org_address",
    "parse_document",
    "process_org_mailbox_once",
    "read_accept_requests",
    "serialize_document",
    "set_request_policy",
    "start_org_request_mailbox_worker_for_app",
    "stop_org_request_mailbox_worker_for_app",
    "signed_roster",
    "verify_minted_org_join_proof",
    "verify_org_join_proof",
]


def agent_org_listing(
    app: Any, params: Mapping[str, Any], *, listed: bool | None, on_changed: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Read or update this device's listing preference for an Agent."""
    from .network.member_agents.listing import agent_org_listing as listing

    return listing(app, params, listed=listed, on_changed=on_changed)


def owner_devices(app, org):
    """Use the same quarantined device directory as published Agent discovery."""
    return owner_devices_for_app(app, org)
