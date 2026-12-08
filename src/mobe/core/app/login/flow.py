# Decision record (step 4 OIDC client merge, t1rd 2026-12-08):
# - The CLI-side OIDC client module was deleted.  LoginError lives here.  The
#   protocol re-exports that had no caller (LOGIN_SCOPE, DeviceAuthorization,
#   OidcEndpoints) are gone; USER_AGENT stays as a same-valued constant for
#   the T11 user-agent test without a new mobe.identity export.
# Decision record (step 5 L2, t1rd ruling (B) 2026-12-08):
# - The daemon mints the invite short link, so the CLI refresh wrapper is
#   gone.  The module name stays in the T11 scan, so it is not rebuilt here.
"""Shared OIDC credential paths and the verification browser helper.

T11 anchor: the daemon package must not import this module and must not read
``secrets/login.json`` directly; offline identity resolution reads ``settings.owner``
and ``MOBE_OWNER`` only.  The identity login/relogin workflow itself is owned
by the daemon onboarding runtime.
"""

from __future__ import annotations

import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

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

__all__ = [
    "CREDENTIAL_VERSION",
    "LOGIN_FILENAME",
    "LoginCredential",
    "LoginError",
    "USER_AGENT",
    "credential_path",
    "read_login_credential",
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
