"""Shared OIDC credential paths, refresh, and verification browser helpers.

T11 anchor: the daemon package must not import this module and must not read
``secrets/login.json`` directly; offline identity resolution reads ``settings.owner``
and ``MOBE_OWNER`` only.  The identity login/relogin workflow itself is owned
by the daemon onboarding runtime.
"""

from __future__ import annotations

import hashlib
import json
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
from mobe.daemon import NetworkProfile
from mobe.kernel import write_private_file_atomic
from mobe.core.app.login.oidc import (
    LOGIN_SCOPE,
    REFRESH_GRANT_TYPE,
    USER_AGENT,
    DeviceAuthorization,
    LoginError,
    OidcEndpoints,
    _fetch_endpoints,
    _request_json,
    _token_error,
)

__all__ = [
    "CREDENTIAL_VERSION",
    "LOGIN_FILENAME",
    "LOGIN_SCOPE",
    "DeviceAuthorization",
    "LoginCredential",
    "LoginError",
    "OidcEndpoints",
    "USER_AGENT",
    "credential_path",
    "read_login_credential",
    "refresh_access_token",
]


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

REFRESH_INTENT_FILENAME = "refresh-intent.json"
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
    """

    from mobe.identity import IdentityTransactionBusy, IdentityTransactionLock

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
        return _refresh_locked(profile, env, mobe_home, path, now, remaining)


def _require_issuer(credential: LoginCredential, profile: NetworkProfile) -> None:
    if credential.issuer != profile.issuer:
        raise LoginError(
            "CREDENTIAL_ISSUER_MISMATCH",
            f"the stored credential belongs to issuer {credential.issuer!r} "
            f"but this profile's issuer is {profile.issuer!r}; re-run "
            "mobe login for this profile",
            data={"credentialIssuer": credential.issuer, "issuer": profile.issuer},
        )


def _refresh_locked(
    profile: NetworkProfile,
    env: Mapping[str, str],
    mobe_home: Path | None,
    path: Path,
    now: Callable[[], datetime],
    remaining: Callable[[], float | None],
) -> str:
    credential = read_login_credential(env, mobe_home=mobe_home)
    _require_issuer(credential, profile)
    intent = path.parent / REFRESH_INTENT_FILENAME
    pending = _pending_intent(intent)
    if pending is not None:
        if pending in ("", _token_digest(credential.refresh_token)):
            raise LoginError(
                "REFRESH_INTERRUPTED",
                "an earlier refresh of this login reached the issuer but its "
                "answer was never saved; the stored refresh token may already "
                "be rotated and is not replayed -- re-run mobe login",
                data={"identityGeneration": credential.identity_generation},
            )
        _clear_intent(intent)
    endpoints = _fetch_endpoints(profile, timeout=remaining())
    _record_intent(intent, credential, now)
    status, payload = _request_json(
        endpoints.token_endpoint,
        data={
            "grant_type": REFRESH_GRANT_TYPE,
            "client_id": profile.client_id,
            "refresh_token": credential.refresh_token,
        },
        timeout=remaining(),
    )
    error = _token_error(status, payload, where="refresh token")
    if error is not None:
        if 400 <= status < 500 and isinstance(payload, dict) and isinstance(
            payload.get("error"), str
        ):
            _clear_intent(intent)
        raise LoginError(
            "REFRESH_FAILED",
            f"refreshing the access token failed ({error}); re-run mobe login",
            data=error.data,
        )
    if not isinstance(payload, dict):
        raise LoginError("REFRESH_FAILED", "refresh response invalid")
    rotated = payload.get("refresh_token")
    if isinstance(rotated, str) and rotated and rotated != credential.refresh_token:
        _write_rotated_credential(
            credential,
            LoginCredential(
                version=CREDENTIAL_VERSION,
                issuer=profile.issuer,
                refresh_token=rotated,
                obtained_at=now().isoformat(),
                identity_generation=credential.identity_generation,
            ),
            env,
            mobe_home,
            intent,
        )
    _clear_intent(intent)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access:
        raise LoginError(
            "REFRESH_FAILED",
            "refresh response has no usable access_token; re-run mobe login",
        )
    return access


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
    path: Path, credential: LoginCredential, now: Callable[[], datetime]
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
    read: LoginCredential,
    rotated: LoginCredential,
    env: Mapping[str, str],
    mobe_home: Path | None,
    intent: Path,
) -> None:
    """Compare-and-swap the rotated refresh token; the caller holds the lock.

    Every locked identity writer is excluded for the whole refresh, so the
    compare only catches a writer that bypassed the lock.  When it fires the
    newer identity wins and the conflict is raised rather than swallowed.
    The intent is dropped only when the stored token differs from the one
    spent; a writer that changed only the generation or removed the file
    leaves the intent, so the spent token is never replayed.
    """

    path = credential_path(env, mobe_home=mobe_home)
    try:
        current = read_login_credential(env, mobe_home=mobe_home)
    except LoginError:
        current = None
    if (
        current is None
        or current.refresh_token != read.refresh_token
        or current.identity_generation != read.identity_generation
    ):
        if current is not None and current.refresh_token != read.refresh_token:
            _clear_intent(intent)
        raise LoginError(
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
    _write_credential(rotated, path)
