"""Positive controls for the fake issuer; these pass without the mint.

Decisions recorded here instead of inline:

* They prove the mint tests fail for want of an implementation, not because
  the fake is wrong: the fake rotates through the invite short link (the CLI
  refresh entry is gone since step 5 L2),
  its ``id_token`` passes today's ``verify_org_join_proof``, and the token
  minted ten minutes in the past is refused today (``ProofExpired``), so the
  "``iat`` is not judged" mint test has discriminating power.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from .support import (
    ACCESS_PREFIX,
    FIRST_REFRESH,
    REFRESH_PREFIX,
    UID,
    IdTokenShape,
    MintingIssuer,
    local_refresh,
    org_errors,
    seed_home,
    short_link_access,
    sign_id_token,
)


def test_fake_rotates_through_the_short_link_refresh(tmp_path: Path) -> None:
    with MintingIssuer() as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        assert short_link_access(issuer, home) == ACCESS_PREFIX + "1"
        assert issuer.received == [FIRST_REFRESH]
        assert local_refresh(home) == issuer.current == REFRESH_PREFIX + "1"
        assert len(issuer.issued_id_tokens) == 1


def test_fake_id_token_passes_the_existing_verifier(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        token = sign_id_token(issuer.issuer, IdTokenShape())
        principal = org.verify_org_join_proof(
            token, time.time(), issuer=issuer.issuer, keys=issuer.keys(), expected_uid=UID
        )
        assert principal.uid == UID
        assert principal.issuer == issuer.issuer


def test_ten_minutes_old_iat_is_refused_by_the_existing_verifier(tmp_path: Path) -> None:
    org = org_errors()
    with MintingIssuer() as issuer:
        token = sign_id_token(issuer.issuer, IdTokenShape(iat_offset=-600))
        with pytest.raises(org.ProofExpired):
            org.verify_org_join_proof(
                token, time.time(), issuer=issuer.issuer, keys=issuer.keys()
            )
