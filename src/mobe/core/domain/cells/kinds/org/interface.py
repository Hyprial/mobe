"""Org kind public face for consumers outside the org domain.

Decisions recorded here instead of inline:

* Opened for the org-join proof port (port v2.2): the app-side principal
  readers and the authority-side redemption entry take the verifier, its
  typed errors and ``VerifiedPrincipal`` from here instead of reaching into
  ``network.join.proof``.
* Step 2 of the org-join mint adds the member-side check
  ``verify_minted_org_join_proof`` (no ``iat`` judgement) and
  ``CLIENT_AUDIENCE``, the client the member requests the token as.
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

__all__ = [
    "CLIENT_AUDIENCE",
    "IAT_CLOCK_SKEW_S",
    "IAT_MAX_AGE_S",
    "MAX_TOKEN_BYTES",
    "IssuerUnavailable",
    "KeysProvider",
    "NotLoggedIn",
    "OrgJoinProofError",
    "PrincipalMismatch",
    "ProofConsumed",
    "ProofExpired",
    "ProofInvalid",
    "VerifiedPrincipal",
    "verify_minted_org_join_proof",
    "verify_org_join_proof",
]
