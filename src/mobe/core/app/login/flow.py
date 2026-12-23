# Decision record (step 4 OIDC client merge, t1rd 2026-12-08):
# - The CLI-side OIDC client module was deleted.  USER_AGENT stays as a
#   same-valued constant for the T11 user-agent test without a new
#   mobe.identity export.
# Decision record (step 5 L2, t1rd ruling (B) 2026-12-08):
# - The daemon mints the invite short link, so the CLI refresh wrapper is
#   gone, and with it LoginError, LoginCredential, read_login_credential,
#   credential_path and _write_credential, which only it and tests used; tests
#   read and write the credential through mobe.identity.  The module keeps the
#   verification browser helper (first_login) and the T11 anchor docstring;
#   its name stays in the T11 scan, so the wrapper is not rebuilt here.
"""Verification browser helper and the login T11 anchor.

T11 anchor: the daemon package must not import this module.  Resident code opens
``secrets/login.json`` only through ``read_login_generation`` and
``IdentityCredentialService``, and neither hands out its contents; offline
identity resolution reads ``settings.owner`` and ``MOBE_OWNER`` only.  The
identity login/relogin workflow itself is owned by the daemon onboarding runtime.
"""

from __future__ import annotations

import webbrowser

from mobe import __version__

__all__ = ["USER_AGENT", "open_verification_uri"]


USER_AGENT = f"mobe-login/{__version__}"


def open_verification_uri(url: str) -> bool:
    """Open ``url`` in the user's browser; any failure degrades to False (the URI is printed anyway)."""

    try:
        return webbrowser.open(url)
    except Exception:  # noqa: BLE001 - any webbrowser failure degrades to print
        return False
