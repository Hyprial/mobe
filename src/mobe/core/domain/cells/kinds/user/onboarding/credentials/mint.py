"""Mint a member-side org-join proof from this home's stored login.

Decisions recorded here instead of inline:

* Step 2 of the org-join mint (plan ``step2-mint-plan.md``, approved by t1rd
  2026-12-07): every ``org.join`` attempt spends the stored refresh token once
  through the shared single flight in ``refresh.py`` and takes the answer's
  ``id_token`` as the proof; nothing is cached or reused.  Discovery and the
  token request go through this package's ``OidcClient`` and the write-back
  through ``write_login_credential``; no login module is imported.
* The rotated refresh token is written back before the ``id_token`` is
  checked, so a proof that fails verification never makes the next mint
  replay a revoked token.  The identity lock is released before the check
  because the injected keys source may fetch over the network.  This order
  stays even though the answer is written before it is verified (KP-273
  review, t1rd 2026-12-08): once the issuer has rotated, the old refresh value
  is already invalid on the server, so declining to write the new one would
  lose the login instead of protecting it.  What keeps a foreign answer out of
  the credential is that the client never follows a redirect, so the answer
  can only come from the issuer's own token endpoint.
* The token is requested as the client the verifier expects in ``aud``
  (``CLIENT_AUDIENCE``); the member check is ``verify_minted_org_join_proof``,
  which does not judge ``iat`` against the local clock.
* Every refusal is one of the org port's typed errors with a fixed ``detail``
  label; no message, data or cause of the underlying failure is passed on, so
  no refresh, access or id token and no issuer response body can reach an
  error text or a log.  OAuth refusals, an interrupted earlier refresh and a
  missing or unreadable credential mean the user must log in again
  (``NotLoggedIn``); a credential for another issuer or a concurrent identity
  change is ``PrincipalMismatch``.
* Mint mapping (t1rd 2026-12-08, ruling A): any other failure that leaves the
  refresh intent on disk is ``NotLoggedIn("relogin-required")`` on the first
  attempt -- a token 3xx, 5xx, timeout, lost or malformed answer
  (``http.client.HTTPException``, ``OSError``) or a non-object answer -- since
  the next attempt would be ``REFRESH_INTERRUPTED`` and retrying cannot help.
  A failure before the intent is written (discovery failure including a
  discovery 3xx, an unreachable issuer, a busy lock) and an answer that
  ``refresh_locked`` accepted far enough to clear the intent (an object
  without ``access_token`` or ``id_token``) stay ``IssuerUnavailable``.
* The test is the durable intent itself, read under the same lock right after
  the failure (``refresh_intent_pending``), not an error code.  A flag on
  ``RefreshError`` or a new code was the alternative; it cannot cover the
  failures that matter most, because ``refresh_locked`` lets whatever the
  injected ``post_token`` raises (``ISSUER_UNREACHABLE``, ``OSError``,
  ``HTTPException``) propagate unchanged, and the CLI refresh relies on that.
  Reading the intent changes nothing on the CLI path.
* ``JoinProof`` keeps the token and its consumed flag in a closure that is the
  instance's ``write_to`` itself (architecture review of #393): the proof's
  only non-dunder attributes are ``principal`` and ``write_to``, so the bytes
  are reachable once through the frame writer and through nothing else.  It
  has no value accessor, no ``__bytes__``, and its ``str``/``repr`` show only
  the principal.
* Threat model of the seal (third architecture review of #393): it guards
  against accidental disclosure and API misuse inside the daemon, meaning
  ``str``/``repr``, logs, error texts, attribute access by name, and a second
  write.  It does not guard against code in the same process that inspects
  frames, closures (``write_to.__closure__``) or memory: such code shares the
  address space and can read anything, so no Python object could stop it.
  ``write_to`` writes to whatever sink it is given, and choosing the sink is
  the caller's duty (the org-join wiring), not something this object can
  enforce.  The path has two hops (t1rd 2026-12-08): on the Python side the
  sink is the invite-redeem request frame sent to the local sidecar, built
  only after the pin check has passed; the connection to the authority, the
  identify step and the fingerprint pin live in the Go sidecar, which writes
  the proof frame only on the connection whose fingerprint equals the pin.
* The HTTP transport is a required argument (architecture review of #393, A7):
  the composition root chooses it; this package never builds a default one.
"""

from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import (
    CLIENT_AUDIENCE,
    IssuerUnavailable,
    KeysProvider,
    NotLoggedIn,
    OrgJoinProofError,
    PrincipalMismatch,
    ProofConsumed,
    VerifiedPrincipal,
    verify_minted_org_join_proof,
)

from ..ports import AuthProfile, HttpTransport, IdentityError
from .credential_store import read_login_credential, read_login_generation, write_login_credential
from .oidc import OidcClient
from .refresh import RefreshBusy, RefreshError, TokenSet, refresh_intent_pending, refresh_locked

_RELOGIN_CODES = {
    "NOT_LOGGED_IN": "no-credential",
    "CREDENTIAL_UNREADABLE": "credential-unreadable",
    "CREDENTIAL_UNPARSEABLE": "credential-unreadable",
    "REFRESH_INTERRUPTED": "relogin-required",
}
_MISMATCH_CODES = {
    "CREDENTIAL_ISSUER_MISMATCH": "credential-issuer-differs",
    "CREDENTIAL_WRITE_CONFLICT": "identity-changed",
}


class JoinProof:
    """A single-use org-join proof; only ``write_to`` reaches its bytes."""

    __slots__ = ("principal", "write_to")

    principal: VerifiedPrincipal
    write_to: Callable[[Any], int]

    def __init__(self, principal: VerifiedPrincipal, write_to: Callable[[Any], int]) -> None:
        self.principal = principal
        self.write_to = write_to

    def __repr__(self) -> str:
        return f"JoinProof(principal={self.principal!r})"

    __str__ = __repr__


def _sealed(token: str, home: Path, generation: int) -> Callable[[Any], int]:
    box = [token.encode("utf-8")]
    guard = threading.Lock()

    def write_to(sink: Any) -> int:
        """Write the token's UTF-8 bytes to ``sink`` once; return the byte count."""

        with guard:
            if not box:
                raise ProofConsumed("already-written")
            data = box.pop()
            current = read_login_generation(home)
            if current is None:
                raise NotLoggedIn("relogin-required")
            if current != generation:
                raise PrincipalMismatch("identity-changed")
        sink.write(data)
        return len(data)

    return write_to


def _org_error(error: IdentityError, intent_kept: bool) -> OrgJoinProofError:
    refused = isinstance(error, RefreshError) and error.oauth_refused
    if error.code == "REFRESH_FAILED" and refused:
        return NotLoggedIn("refresh-refused")
    if error.code in _RELOGIN_CODES:
        return NotLoggedIn(_RELOGIN_CODES[error.code])
    if error.code in _MISMATCH_CODES:
        return PrincipalMismatch(_MISMATCH_CODES[error.code])
    if intent_kept:
        return NotLoggedIn("relogin-required")
    if isinstance(error, RefreshBusy):
        return IssuerUnavailable("login-busy")
    if error.code == "REFRESH_FAILED":
        return IssuerUnavailable("refresh-unanswered")
    return IssuerUnavailable("issuer-unreachable")


def _refresh(
    home: Path,
    *,
    issuer: str,
    transport: HttpTransport,
    remaining: Callable[[], float | None],
    client_id: str = CLIENT_AUDIENCE,
) -> TokenSet:
    client = OidcClient(transport)
    profile = AuthProfile(issuer=issuer, client_id=client_id)
    return refresh_locked(
        home,
        issuer=issuer,
        client_id=client_id,
        fetch_endpoints=lambda timeout: client.fetch_endpoints(profile, timeout=timeout),
        post_token=client.post_refresh,
        write_credential=write_login_credential,
        now=lambda: datetime.now(UTC),
        remaining=remaining,
    )


def mint_org_join_proof(
    home: Path,
    *,
    issuer: str,
    uid: str,
    keys: KeysProvider,
    acquire_lock: Callable[[float | None], AbstractContextManager[Any]],
    busy: type[BaseException],
    transport: HttpTransport,
    timeout: float | None = None,
) -> JoinProof:
    """Refresh once under the identity lock and seal the answer's ``id_token``."""

    deadline = None if timeout is None else time.monotonic() + timeout

    def remaining() -> float | None:
        if deadline is None:
            return None
        return max(0.0, deadline - time.monotonic())

    tokens: TokenSet | None = None
    error: OrgJoinProofError = IssuerUnavailable("refresh-incomplete")
    intent_kept = False
    try:
        with acquire_lock(remaining()):
            generation = read_login_credential(mobe_home=home).identity_generation
            if generation is None:
                raise NotLoggedIn("relogin-required")
            try:
                tokens = _refresh(
                    Path(home), issuer=issuer, transport=transport, remaining=remaining
                )
            except Exception:
                intent_kept = refresh_intent_pending(Path(home))
                raise
    except busy:
        error = IssuerUnavailable("identity-busy")
    except IdentityError as failure:
        error = _org_error(failure, intent_kept)
    except OSError:
        error = (
            NotLoggedIn("relogin-required") if intent_kept else IssuerUnavailable("credential-io")
        )
    except http.client.HTTPException:
        error = (
            NotLoggedIn("relogin-required")
            if intent_kept
            else IssuerUnavailable("issuer-answer-malformed")
        )
    if tokens is None:
        raise error
    if tokens.id_token is None:
        raise IssuerUnavailable("no-id-token")
    principal = verify_minted_org_join_proof(
        tokens.id_token, time.time(), issuer=issuer, keys=keys, expected_uid=uid
    )
    return JoinProof(principal, _sealed(tokens.id_token, home, generation))


__all__ = [
    "JoinProof",
    "mint_org_join_proof",
]
