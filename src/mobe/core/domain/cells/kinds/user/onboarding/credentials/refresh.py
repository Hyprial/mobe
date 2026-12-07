"""The single refresh-grant flight of one home (KP-270 / KP-271).

Decisions recorded here instead of inline:

* Moved unchanged from ``mobe.core.app.login.flow`` (step 2 of the org-join
  mint, approved by t1rd 2026-12-07) so the CLI refresh and the member-side
  org-join mint share one implementation.  The CLI keeps a thin wrapper that
  takes the lock and converts errors; the mint reaches this module through
  ``IdentityCredentialService``.
* Precondition: the caller holds the home's ``IdentityTransactionLock``.
  Under it: re-read the credential, check the intent, discovery, persist the
  intent, token request, clear the intent on an OAuth 4xx refusal and keep it
  otherwise, compare-and-swap the rotated refresh token, clear the intent.
* Network and the credential write are injected (``fetch_endpoints``,
  ``post_token``, ``write_credential``).  Whatever they raise propagates
  unchanged and leaves the intent in place.
* ``RefreshError`` is an ``IdentityError`` whose codes and messages equal the
  former ``LoginError`` ones; ``status`` and ``oauth_refused`` tell an OAuth
  4xx refusal from an unproven answer, both of which are ``REFRESH_FAILED``.
* ``TokenSet`` returns the access token and the answer's ``id_token``; neither
  is persisted nor shown in ``repr``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from mobe.kernel import write_private_file_atomic

from ..ports import IdentityError
from .credential_store import (
    CREDENTIAL_VERSION,
    IdentityCredential,
    credential_path,
    read_login_credential,
)
from .oidc import _token_error

REFRESH_GRANT_TYPE = "refresh_token"
REFRESH_INTENT_FILENAME = "refresh-intent.json"


class RefreshError(IdentityError):
    """A refused refresh; ``status`` is the token endpoint's HTTP status, if any."""

    def __init__(
        self,
        code: str,
        message: str,
        data: Mapping[str, Any] | None = None,
        *,
        status: int | None = None,
        oauth_refused: bool = False,
    ) -> None:
        super().__init__(code, message, data)
        self.status = status
        self.oauth_refused = oauth_refused


@dataclass(frozen=True, slots=True)
class TokenSet:
    access_token: str = field(repr=False)
    id_token: str | None = field(repr=False, default=None)


def refresh_locked(
    home: Path,
    *,
    issuer: str,
    client_id: str,
    fetch_endpoints: Callable[[float | None], Any],
    post_token: Callable[[str, Mapping[str, str], float | None], tuple[int, Any]],
    write_credential: Callable[[IdentityCredential, Path], None],
    now: Callable[[], datetime],
    remaining: Callable[[], float | None],
) -> TokenSet:
    """Spend the stored refresh token once; the caller holds the identity lock."""

    path = credential_path(mobe_home=home)
    credential = read_login_credential(mobe_home=home)
    require_issuer(credential, issuer)
    intent = path.parent / REFRESH_INTENT_FILENAME
    pending = _pending_intent(intent)
    if pending is not None:
        if pending in ("", _token_digest(credential.refresh_token)):
            raise RefreshError(
                "REFRESH_INTERRUPTED",
                "an earlier refresh of this login reached the issuer but its "
                "answer was never saved; the stored refresh token may already "
                "be rotated and is not replayed -- re-run mobe login",
                data={"identityGeneration": credential.identity_generation},
            )
        _clear_intent(intent)
    endpoints = fetch_endpoints(remaining())
    _record_intent(intent, credential, now)
    status, payload = post_token(
        endpoints.token_endpoint,
        {
            "grant_type": REFRESH_GRANT_TYPE,
            "client_id": client_id,
            "refresh_token": credential.refresh_token,
        },
        remaining(),
    )
    error = _token_error(status, payload, where="refresh token")
    if error is not None:
        refused = 400 <= status < 500 and isinstance(payload, dict) and isinstance(
            payload.get("error"), str
        )
        if refused:
            _clear_intent(intent)
        raise RefreshError(
            "REFRESH_FAILED",
            f"refreshing the access token failed ({error}); re-run mobe login",
            data=error.data,
            status=status,
            oauth_refused=refused,
        )
    if not isinstance(payload, dict):
        raise RefreshError("REFRESH_FAILED", "refresh response invalid", status=status)
    rotated = payload.get("refresh_token")
    if isinstance(rotated, str) and rotated and rotated != credential.refresh_token:
        _write_rotated_credential(
            home,
            credential,
            IdentityCredential(
                version=CREDENTIAL_VERSION,
                issuer=issuer,
                refresh_token=rotated,
                obtained_at=now().isoformat(),
                identity_generation=credential.identity_generation,
            ),
            intent,
            write_credential,
        )
    _clear_intent(intent)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access:
        raise RefreshError(
            "REFRESH_FAILED",
            "refresh response has no usable access_token; re-run mobe login",
            status=status,
        )
    id_token = payload.get("id_token")
    return TokenSet(
        access_token=access,
        id_token=id_token if isinstance(id_token, str) and id_token else None,
    )


def require_issuer(credential: IdentityCredential, issuer: str) -> None:
    """Refuse a credential that belongs to another issuer."""

    if credential.issuer != issuer:
        raise RefreshError(
            "CREDENTIAL_ISSUER_MISMATCH",
            f"the stored credential belongs to issuer {credential.issuer!r} "
            f"but this profile's issuer is {issuer!r}; re-run "
            "mobe login for this profile",
            data={"credentialIssuer": credential.issuer, "issuer": issuer},
        )


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _pending_intent(path: Path) -> str | None:
    """The recorded digest; ``""`` when an intent exists but cannot be read."""

    try:
        record = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ""
    digest = record.get("refreshTokenSha256") if isinstance(record, dict) else None
    return digest if isinstance(digest, str) and digest else ""


def _record_intent(
    path: Path, credential: IdentityCredential, now: Callable[[], datetime]
) -> None:
    record = {
        "version": 1,
        "refreshTokenSha256": _token_digest(credential.refresh_token),
        "identityGeneration": credential.identity_generation,
        "startedAt": now().isoformat(),
    }
    write_private_file_atomic(
        path, json.dumps(record, sort_keys=True).encode("utf-8")
    )


def _clear_intent(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        return


def _write_rotated_credential(
    home: Path,
    read: IdentityCredential,
    rotated: IdentityCredential,
    intent: Path,
    write_credential: Callable[[IdentityCredential, Path], None],
) -> None:
    """Compare-and-swap the rotated refresh token; the caller holds the lock.

    Every locked identity writer is excluded for the whole refresh, so the
    compare only catches a writer that bypassed the lock.  When it fires the
    newer identity wins and the conflict is raised rather than swallowed.
    The intent is dropped only when the stored token differs from the one
    spent; a writer that changed only the generation or removed the file
    leaves the intent, so the spent token is never replayed.
    """

    try:
        current = read_login_credential(mobe_home=home)
    except IdentityError:
        current = None
    if (
        current is None
        or current.refresh_token != read.refresh_token
        or current.identity_generation != read.identity_generation
    ):
        if current is not None and current.refresh_token != read.refresh_token:
            _clear_intent(intent)
        raise RefreshError(
            "CREDENTIAL_WRITE_CONFLICT",
            "secrets/login.json changed while the access token was being "
            "refreshed (a login or logout committed); the rotated refresh "
            "token was discarded -- retry against the current identity",
            data={
                "identityGeneration": read.identity_generation,
                "currentIdentityGeneration": (
                    None if current is None else current.identity_generation
                ),
            },
        )
    write_credential(rotated, credential_path(mobe_home=home))


__all__ = [
    "REFRESH_GRANT_TYPE",
    "REFRESH_INTENT_FILENAME",
    "RefreshError",
    "TokenSet",
    "refresh_locked",
    "require_issuer",
]
