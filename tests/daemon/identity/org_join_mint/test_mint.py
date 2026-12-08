"""The member-side org-join proof mint: accepted paths.

Decisions recorded here instead of inline:

* Each test asserts how many refresh requests the issuer saw and which
  values; the mint is reached as ``IdentityCredentialService`` through
  ``mobe.identity``, the daemon's controlled channel.
* "``iat`` is not judged" uses a token issued ten minutes before the local
  clock; ``test_fake_issuer_control`` shows that token is refused by the
  authority-side verifier today.
"""

from __future__ import annotations

from pathlib import Path

from .support import (
    FIRST_REFRESH,
    REFRESH_PREFIX,
    UID,
    IdTokenShape,
    MintingIssuer,
    local_refresh,
    mint,
    org_errors,
    seed_home,
)


def test_mint_returns_a_proof_and_rotates_the_local_refresh(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())

        assert isinstance(proof.principal, org.VerifiedPrincipal)
        assert proof.principal.uid == UID
        assert proof.principal.issuer == issuer.issuer
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"
        assert issuer.state.family_revoked is False


def test_second_mint_spends_the_rotated_refresh(tmp_path: Path) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        first = mint(home, issuer=issuer.issuer, keys=issuer.keys())
        second = mint(home, issuer=issuer.issuer, keys=issuer.keys())

        assert first.principal.uid == second.principal.uid == UID
        assert issuer.received == [FIRST_REFRESH, REFRESH_PREFIX + "1"]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "2"
        assert issuer.state.family_revoked is False


def test_mint_does_not_judge_iat(tmp_path: Path) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        issuer.state.id_token = IdTokenShape(iat_offset=-600)
        proof = mint(home, issuer=issuer.issuer, keys=issuer.keys())

        assert proof.principal.uid == UID
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == REFRESH_PREFIX + "1"
