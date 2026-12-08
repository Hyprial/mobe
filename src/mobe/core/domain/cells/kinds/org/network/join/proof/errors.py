"""Typed refusals of the org-join proof port.

Decisions recorded here instead of inline:

* ``str()`` carries only a fixed category text and the stable ``code``; the
  optional ``detail`` is a non-sensitive diagnostic label and is never part of
  ``str()``/``repr()`` unless the caller reads it.  No token, token fragment,
  JWKS content or issuer response body may ever be placed in ``detail``.
* ``JOIN_PROOF_CONSUMED`` is defined here but not used by this step and is
  never put on the wire (it is a programming error).
"""

from __future__ import annotations


class OrgJoinProofError(Exception):
    code: str = "JOIN_PROOF_ERROR"
    category: str = "org join proof refused"

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(f"{self.category} ({self.code})")
        self.detail = detail

    def __str__(self) -> str:
        return f"{self.category} ({self.code})"

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.code})"


class NotLoggedIn(OrgJoinProofError):
    code = "JOIN_NOT_LOGGED_IN"
    category = "this home is not logged in"


class PrincipalMismatch(OrgJoinProofError):
    code = "JOIN_IDENTITY_MISMATCH"
    category = "identity does not match the bound account"


class ProofExpired(OrgJoinProofError):
    code = "JOIN_PROOF_EXPIRED"
    category = "proof is outside its validity window"


class ProofInvalid(OrgJoinProofError):
    code = "JOIN_PROOF_INVALID"
    category = "proof is not valid"


class IssuerUnavailable(OrgJoinProofError):
    code = "JOIN_PROOF_UNAVAILABLE"
    category = "issuer keys are unavailable"


class ProofConsumed(OrgJoinProofError):
    code = "JOIN_PROOF_CONSUMED"
    category = "proof was already consumed"
