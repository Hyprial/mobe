"""The CLI refresh treats an issuer redirect as ISSUER_UNREACHABLE (step 4, Q1).

Decision record (t1rd 2026-12-08, Q1): after the merge the CLI refresh runs on
the one credential-package OIDC client, so a 3xx on discovery or on the token
request is ``ISSUER_UNREACHABLE`` as in KP-273, never a status code that ends
as ``REFRESH_FAILED`` or ``DISCOVERY_UNAVAILABLE``.  The redirect target is
never contacted and the stored refresh token is unchanged.  A token-request
redirect leaves the refresh intent in place, so the next refresh refuses to
replay the token (``REFRESH_INTERRUPTED``, KP-271); a discovery redirect
happens before the intent is written, so it has no second-call assertion.

The code assertion comes last so the other properties are exercised today.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.login.flow import LoginError, refresh_access_token

from .support import RedirectingIssuer, make_home, profile_for, seed_credential


def _refresh(issuer: RedirectingIssuer, home: Path) -> str:
    return refresh_access_token(
        profile_for(issuer.issuer),
        environ={"MOBE_HOME": str(home), "MOBE_OWNER": ""},
        mobe_home=home,
    )


def test_cli_refresh_discovery_redirect_is_issuer_unreachable(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    with RedirectingIssuer(redirect_discovery=True) as issuer:
        target = seed_credential(home, issuer.issuer)
        before = target.read_bytes()
        with pytest.raises(LoginError) as caught:
            _refresh(issuer, home)
        assert "GET /.well-known/openid-configuration" in issuer.hits
        assert issuer.followed() == []
        assert not any(hit.startswith("POST ") for hit in issuer.hits)
    assert target.read_bytes() == before
    assert caught.value.code == "ISSUER_UNREACHABLE"


def test_cli_refresh_token_redirect_is_issuer_unreachable_then_interrupted(
    tmp_path: Path,
) -> None:
    home = make_home(tmp_path)
    with RedirectingIssuer(redirect_discovery=False) as issuer:
        target = seed_credential(home, issuer.issuer)
        before = target.read_bytes()
        with pytest.raises(LoginError) as first:
            _refresh(issuer, home)
        assert "POST /token" in issuer.hits
        assert issuer.followed() == []
        assert target.read_bytes() == before
        posts_after_first = [hit for hit in issuer.hits if hit.startswith("POST ")]
        with pytest.raises(LoginError) as second:
            _refresh(issuer, home)
        assert [hit for hit in issuer.hits if hit.startswith("POST ")] == posts_after_first
        assert issuer.followed() == []
    assert target.read_bytes() == before
    assert second.value.code == "REFRESH_INTERRUPTED"
    assert first.value.code == "ISSUER_UNREACHABLE"
