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
  policy helpers, worker lifecycle hooks, and ``ipc_org_address`` /
  ``ipc_org_request_policy_set`` are exposed through this face from
  ``network.request`` without pulling edge/app modules at import time.
"""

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
from .network.request import (
    ADDRESS_SCHEME,
    AdmissionPrecheckPort,
    CredentialIssuerPort,
    IssuedCredentialReply,
    MailboxClosed,
    MailboxCreated,
    MailboxReplyReceipt,
    MailboxRequestInvalid,
    MailboxRequestItem,
    MailboxRequestPage,
    MailboxRequestReceipt,
    MailboxRequestView,
    MailboxVerifierUnavailable,
    OrgAddress,
    OrgCredentialIssuer,
    OrgRequestMailboxPort,
    OrgRequestMailboxWorker,
    RequestMailboxPorts,
    RequestVerifierPort,
    VerifiedMailboxRequest,
    build_org_credential_issuer,
    decode_address,
    encode_address,
    ipc_org_address,
    ipc_org_request_policy_set,
    notify_org_request_policy_changed_for_app,
    org_accept_requests,
    org_address,
    process_org_mailbox_once,
    read_accept_requests,
    set_request_policy,
    start_org_request_mailbox_worker_for_app,
    stop_org_request_mailbox_worker_for_app,
)

from .network.request.requester import MailboxRequester


def join_approved_request(app, link):
    from .network.ipc import ipc_org_join

    return ipc_org_join(app, {"link": link})


__all__ = [
    "MailboxRequester",
    "join_approved_request",
    "ADDRESS_SCHEME",
    "AdmissionPrecheckPort",
    "CLIENT_AUDIENCE",
    "CredentialIssuerPort",
    "IAT_CLOCK_SKEW_S",
    "IAT_MAX_AGE_S",
    "IssuedCredentialReply",
    "IssuerUnavailable",
    "KeysProvider",
    "MAX_TOKEN_BYTES",
    "MailboxClosed",
    "MailboxCreated",
    "MailboxReplyReceipt",
    "MailboxRequestInvalid",
    "MailboxRequestItem",
    "MailboxRequestPage",
    "MailboxRequestReceipt",
    "MailboxRequestView",
    "MailboxVerifierUnavailable",
    "NotLoggedIn",
    "OrgAddress",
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
    "decode_address",
    "encode_address",
    "ipc_org_address",
    "ipc_org_request_policy_set",
    "notify_org_request_policy_changed_for_app",
    "org_accept_requests",
    "org_address",
    "process_org_mailbox_once",
    "read_accept_requests",
    "set_request_policy",
    "start_org_request_mailbox_worker_for_app",
    "stop_org_request_mailbox_worker_for_app",
    "verify_minted_org_join_proof",
    "verify_org_join_proof",
]
