"""Org-join proof port: verify an issuer id token as a join proof.

Decisions recorded here instead of inline:

* Port v2.2 (architecture review of PR #379): the pure verification, its
  typed errors and ``VerifiedPrincipal`` live in the org join domain next to
  the authority-side redemption handler.  Reading this machine's principal
  from settings stays in ``mobe.core.app.identity.org_join`` and reaches the
  handler through the composition root, so the domain never imports the app.
* The keys source is a required ``KeysProvider`` argument; how keys are
  fetched is chosen by the composition root (for example
  ``mobe.core.app.identity.jwks.issuer_keys_source``).
"""

from .errors import (
    IssuerUnavailable,
    NotLoggedIn,
    OrgJoinProofError,
    PrincipalMismatch,
    ProofConsumed,
    ProofExpired,
    ProofInvalid,
)
from .verified import VerifiedPrincipal
from .proof import (
    CLIENT_AUDIENCE,
    IAT_CLOCK_SKEW_S,
    IAT_MAX_AGE_S,
    MAX_TOKEN_BYTES,
    KeysProvider,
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
