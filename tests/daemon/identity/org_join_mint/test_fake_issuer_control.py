"""Positive controls for the fake issuer; these pass without the mint.

Decisions recorded here instead of inline:

* They prove the mint tests fail for want of an implementation, not because
  the fake is wrong: its ``id_token`` passes today's ``verify_org_join_proof``,
  and the token minted ten minutes in the past is refused today
  (``ProofExpired``), so the "``iat`` is not judged" mint test has
  discriminating power.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from .support import (
    UID,
    IdTokenShape,
    MintingIssuer,
    org_errors,
    sign_id_token,
)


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
