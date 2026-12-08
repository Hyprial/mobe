# Decision record (step 4 OIDC client merge, t1rd 2026-12-08):
# - The CLI-side OIDC client module was deleted.  refresh_access_token is the
#   CLI assembly point: it builds the issuer transport with issuer_transport
#   (the rule the daemon's onboarding assembly points share) from os.environ,
#   not from the ``environ`` argument, which only locates the home, and hands
#   it to the identity credential service, which runs the one OidcClient.  A
#   3xx is therefore ISSUER_UNREACHABLE here as in the daemon (Q1).
# - LoginError now lives here.  The protocol re-exports that had no caller
#   (LOGIN_SCOPE, DeviceAuthorization, OidcEndpoints) are gone; USER_AGENT
#   stays as a same-valued constant for the T11 user-agent test without a new
#   mobe.identity export.
"""Shared OIDC credential paths, refresh, and verification browser helpers.

T11 anchor: the daemon package must not import this module and must not read
``secrets/login.json`` directly; offline identity resolution reads ``settings.owner``
and ``MOBE_OWNER`` only.  The identity login/relogin workflow itself is owned
by the daemon onboarding runtime.
"""

from __future__ import annotations

import os
import time
import webbrowser
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from mobe.identity import (
    CREDENTIAL_VERSION,
    LOGIN_FILENAME,
    IdentityCredential,
    IdentityError,
    identity_credential_path,
    read_identity_credential,
    write_identity_credential,
)
from mobe import __version__
from mobe.daemon import NetworkProfile
from mobe.core.app.configuration.network_profile import issuer_transport

__all__ = [
    "CREDENTIAL_VERSION",
    "LOGIN_FILENAME",
    "LoginCredential",
    "LoginError",
    "USER_AGENT",
    "credential_path",
    "read_login_credential",
    "refresh_access_token",
]


USER_AGENT = f"mobe-login/{__version__}"


class LoginError(Exception):
    """A structured login failure; ``code``/``data`` feed the CLI's JSON."""

    def __init__(
        self, code: str, message: str, data: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data or {}


# -- records -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LoginCredential:
    """The whole content of ``secrets/login.json`` — refresh token only.

    ⚠️ The access token never reaches this record (T10: writing it is a
    mutation-red).  ``issuer`` scopes the credential to one profile so a
    later profile switch cannot silently reuse another issuer's token.
    """

    version: int
    issuer: str
    refresh_token: str
    obtained_at: str
    #: Monotonic identity-commit counter (``generation.py``): rides the
    #: credential's atomic write so a daemon can detect a newer login.
    identity_generation: int | None = None

    def as_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "version": self.version,
            "issuer": self.issuer,
            "refreshToken": self.refresh_token,
            "obtainedAt": self.obtained_at,
        }
        if self.identity_generation is not None:
            record["identityGeneration"] = self.identity_generation
        return record


# -- paths and credential I/O -------------------------------------------------


def credential_path(
    environ: Mapping[str, str] | None = None,
    *,
    mobe_home: Path | None = None,
) -> Path:
    """The shared ``$MOBE_HOME/secrets/login.json`` path rule."""

    return identity_credential_path(environ, mobe_home=mobe_home)


def _login_error(error: IdentityError) -> LoginError:
    return LoginError(error.code, str(error), data=dict(error.data))


def read_login_credential(
    environ: Mapping[str, str] | None = None,
    *,
    mobe_home: Path | None = None,
) -> LoginCredential:
    """Load the shared credential record and preserve CLI error semantics."""

    try:
        credential = read_identity_credential(
            environ, mobe_home=mobe_home
        )
    except IdentityError as error:
        raise _login_error(error) from error
    return LoginCredential(
        version=credential.version,
        issuer=credential.issuer,
        refresh_token=credential.refresh_token,
        obtained_at=credential.obtained_at,
        identity_generation=credential.identity_generation,
    )


def _write_credential(credential: LoginCredential, path: Path) -> None:
    """Delegate the validate-verify-restore credential write to identity."""

    try:
        write_identity_credential(
            IdentityCredential(
                version=credential.version,
                issuer=credential.issuer,
                refresh_token=credential.refresh_token,
                obtained_at=credential.obtained_at,
                identity_generation=credential.identity_generation,
            ),
            path,
        )
    except IdentityError as error:
        raise _login_error(error) from error


def open_verification_uri(url: str) -> bool:
    """Open ``url`` in the user's browser; any failure degrades to False (the URI is printed anyway)."""

    try:
        return webbrowser.open(url)
    except Exception:  # noqa: BLE001 - any webbrowser failure degrades to print
        return False


# -- refresh (U3's enrollment interface) ---------------------------------------------

REFRESH_LOCK_TIMEOUT_SECONDS = 10.0


def refresh_access_token(
    profile: NetworkProfile,
    *,
    environ: Mapping[str, str] | None = None,
    mobe_home: Path | None = None,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
    now: Callable[[], datetime] | None = None,
    timeout: float | None = None,
    lock_timeout: float = REFRESH_LOCK_TIMEOUT_SECONDS,
) -> str:
    """Exchange the stored refresh token for a fresh access token.

    The read, the token request, and the write-back of a rotated refresh
    token run as one transaction under the home's identity lock, so two
    refreshes never spend the same single-use token (KP-270).  Waiting for
    the lock is bounded by ``lock_timeout`` and by ``timeout``; when the lock
    stays busy nothing is sent (``CREDENTIAL_BUSY``).

    Before the token request a refresh intent (the SHA-256 of the token being
    spent) is persisted next to the credential and removed only once the
    answer proves the outcome.  An intent that still names the stored token
    means an earlier request may have rotated it at the issuer without the
    answer being saved; that token is never replayed and the caller is told
    to log in again (``REFRESH_INTERRUPTED``, KP-271).

    The transaction itself is the identity credential service's single
    refresh flight; this wrapper takes the lock, picks the issuer transport,
    injects this module's write helper, and converts identity errors to
    ``LoginError``.
    """

    from mobe.identity import (
        IdentityCredentialService,
        IdentityTransactionBusy,
        IdentityTransactionLock,
    )

    env = os.environ if environ is None else environ
    now = now or (lambda: datetime.now(UTC))
    _require_issuer(read_login_credential(env, mobe_home=mobe_home), profile)
    deadline = None if timeout is None else time.monotonic() + timeout

    def remaining() -> float | None:
        if deadline is None:
            return None
        return max(0.0, deadline - time.monotonic())

    path = credential_path(env, mobe_home=mobe_home)
    budget = remaining()
    wait = lock_timeout if budget is None else min(lock_timeout, budget)
    try:
        transaction = IdentityTransactionLock.acquire(path.parent.parent, timeout=wait)
    except IdentityTransactionBusy as error:
        raise LoginError(
            "CREDENTIAL_BUSY",
            "an identity transaction is in progress; nothing was sent to the "
            "issuer -- retry shortly",
        ) from error
    with transaction:
        try:
            tokens = IdentityCredentialService().refresh_access_token(
                path.parent.parent,
                issuer=profile.issuer,
                client_id=profile.client_id,
                transport=issuer_transport(os.environ),
                write_credential=lambda credential, target: _write_credential(
                    LoginCredential(
                        version=credential.version,
                        issuer=credential.issuer,
                        refresh_token=credential.refresh_token,
                        obtained_at=credential.obtained_at,
                        identity_generation=credential.identity_generation,
                    ),
                    target,
                ),
                now=now,
                remaining=remaining,
            )
        except IdentityError as error:
            raise _login_error(error) from error
    return tokens.access_token


def _require_issuer(credential: LoginCredential, profile: NetworkProfile) -> None:
    if credential.issuer != profile.issuer:
        raise LoginError(
            "CREDENTIAL_ISSUER_MISMATCH",
            f"the stored credential belongs to issuer {credential.issuer!r} "
            f"but this profile's issuer is {profile.issuer!r}; re-run "
            "mobe login for this profile",
            data={"credentialIssuer": credential.issuer, "issuer": profile.issuer},
        )
