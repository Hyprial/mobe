"""The member-side org-join proof mint: refusals and their typed errors.

Decisions recorded here instead of inline:

* Errors are the org port's typed errors from
  ``mobe.core.domain.cells.kinds.org.interface``.
* An OAuth 4xx ``invalid_grant`` clears the refresh intent (the KP-270/271
  single-flight core moves down unchanged, see
  ``tests/shell/login/refresh/test_single_flight.py``), so a second mint sends
  the same stored value again and is refused again: ``[FIRST, FIRST]``
  (t257, 2026-12-07).  Only a lost answer forbids any replay.
* Mint mapping (t1rd 2026-12-08, ruling A): once the refresh intent is on
  disk, every failure is ``NotLoggedIn("relogin-required")`` on the first
  mint -- a lost answer, a token 3xx, 5xx or timeout -- because the next mint
  would be ``REFRESH_INTERRUPTED`` anyway.  Failures before the intent is
  written (discovery failure including a discovery 3xx, an unreachable
  issuer, a busy lock) stay ``IssuerUnavailable`` and send no token request.
  An intent naming another
  token (left by an earlier login) is cleared before discovery, so it never
  turns a discovery failure into ``relogin-required``.
* When the issuer answered and rotated but the ``id_token`` is missing or does
  not verify, the rotated refresh must already be written back, otherwise the
  next mint would replay a revoked token.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from .support import (
    FIRST_REFRESH,
    OTHER_KID,
    OTHER_SUB,
    OTHER_UID,
    REFRESH_PREFIX,
    IdTokenShape,
    MintingIssuer,
    keys_provider,
    local_refresh,
    mint,
    org_errors,
    seed_home,
)


def test_no_credential_is_not_logged_in(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = tmp_path / "home"
        (home / "secrets").mkdir(parents=True, mode=0o700)
        home.chmod(0o700)
        with pytest.raises(org.NotLoggedIn):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == []


def test_unreadable_credential_is_not_logged_in(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        (home / "secrets" / "login.json").write_text("{not json", encoding="utf-8")
        with pytest.raises(org.NotLoggedIn):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == []


def test_refused_refresh_is_not_logged_in_twice(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.active = REFRESH_PREFIX + "elsewhere"
        for _ in range(2):
            with pytest.raises(org.NotLoggedIn):
                mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == [FIRST_REFRESH, FIRST_REFRESH]
        assert issuer.state.family_revoked is False


def test_lost_answer_is_never_replayed(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.drop_responses = 1
        with pytest.raises(org.NotLoggedIn) as first:
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert first.value.detail == "relogin-required"
        assert issuer.current == REFRESH_PREFIX + "1"

        with pytest.raises(org.NotLoggedIn):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())

        assert issuer.received == [FIRST_REFRESH]
        assert issuer.state.family_revoked is False
        assert local_refresh(home) == FIRST_REFRESH


@pytest.mark.parametrize("status", [500, 502, 503])
def test_server_error_is_relogin_required(tmp_path: Path, status: int) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_status_override = status
        with pytest.raises(org.NotLoggedIn) as refused:
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert refused.value.detail == "relogin-required"
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == FIRST_REFRESH


def test_token_redirect_is_relogin_required(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_redirect = True
        with pytest.raises(org.NotLoggedIn) as refused:
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert refused.value.detail == "relogin-required"
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == FIRST_REFRESH


def test_token_timeout_is_relogin_required(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.token_delay = 2.0
        with pytest.raises(org.NotLoggedIn) as refused:
            mint(home, issuer=issuer.issuer, keys=issuer.keys(), timeout=1.0)
        assert refused.value.detail == "relogin-required"
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == FIRST_REFRESH


def test_discovery_redirect_is_issuer_unavailable(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_redirect = True
        with pytest.raises(org.IssuerUnavailable):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == []
        assert local_refresh(home) == FIRST_REFRESH


def test_discovery_down_is_issuer_unavailable(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.discovery_down = True
        with pytest.raises(org.IssuerUnavailable):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == []
        assert local_refresh(home) == FIRST_REFRESH


def test_unreachable_issuer_is_issuer_unavailable(tmp_path: Path) -> None:
    org = org_errors()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{probe.getsockname()[1]}"
    home = seed_home(tmp_path, closed)
    with pytest.raises(org.IssuerUnavailable):
        mint(home, issuer=closed, keys=keys_provider(closed), timeout=3.0)
    assert local_refresh(home) == FIRST_REFRESH


def test_busy_identity_lock_is_issuer_unavailable(tmp_path: Path) -> None:
    from mobe.identity import IdentityTransactionLock

    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        with IdentityTransactionLock.acquire(home):
            with pytest.raises(org.IssuerUnavailable):
                mint(home, issuer=issuer.issuer, keys=issuer.keys(), timeout=0.3)
        assert issuer.received == []
        assert local_refresh(home) == FIRST_REFRESH


def test_answer_without_id_token_is_issuer_unavailable(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.id_token = IdTokenShape(include=False)
        with pytest.raises(org.IssuerUnavailable):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"


@pytest.mark.parametrize(
    "shape",
    [IdTokenShape(sign_with="other"), IdTokenShape(kid=OTHER_KID)],
    ids=["wrong-signature", "unknown-kid"],
)
def test_bad_id_token_is_proof_invalid(tmp_path: Path, shape: IdTokenShape) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.id_token = shape
        with pytest.raises(org.ProofInvalid):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"


def test_sub_differing_from_uid_is_principal_mismatch(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.id_token = IdTokenShape(sub=OTHER_SUB)
        with pytest.raises(org.PrincipalMismatch):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"


def test_uid_differing_from_sub_is_principal_mismatch(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        with pytest.raises(org.PrincipalMismatch):
            mint(home, issuer=issuer.issuer, keys=issuer.keys(), uid=OTHER_UID)
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"


def test_credential_of_another_issuer_is_principal_mismatch(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer, MintingIssuer() as other:
        home = seed_home(tmp_path, other.issuer)
        with pytest.raises(org.PrincipalMismatch):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == []
        assert other.received == []
        assert local_refresh(home) == FIRST_REFRESH


def test_stale_intent_of_another_token_does_not_turn_discovery_failure_into_relogin(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        stale = hashlib.sha256(b"refresh-of-an-earlier-login").hexdigest()
        intent = home / "secrets" / "refresh-intent.json"
        intent.write_text(json.dumps({"version": 1, "refreshTokenSha256": stale}))
        intent.chmod(0o600)
        issuer.state.discovery_down = True
        with pytest.raises(org.IssuerUnavailable):
            mint(home, issuer=issuer.issuer, keys=issuer.keys())
        assert issuer.received == []
        assert local_refresh(home) == FIRST_REFRESH
