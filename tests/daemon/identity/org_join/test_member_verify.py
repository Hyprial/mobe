"""Member-side verification of a freshly minted org-join proof.

Decisions recorded here instead of inline:

* ``verify_minted_org_join_proof`` is taken to share the signature of
  ``verify_org_join_proof`` (``token, now, *, issuer, keys, expected_uid``)
  and is looked up at call time so each test fails on its own while missing.
* It does not judge ``iat`` (v2.1 section 2.4): ten minutes before or after
  ``now`` both pass; signature, ``iss``, ``aud``, ``exp`` and ``expected_uid``
  are judged exactly as the authority-side verifier does.
* The ``iat`` cases include a control showing today's verifier refuses them.
"""

from __future__ import annotations

import pytest

from mobe.core.domain.cells.kinds.org import interface as org

from .support import ISSUER, NOW, default_claims, make_token


def verify(token, keys_source, **kw):
    entry = getattr(org, "verify_minted_org_join_proof")
    return entry(token, NOW, issuer=ISSUER, keys=keys_source, **kw)


def claims(**over) -> dict:
    value = default_claims()
    value.update(over)
    return value


UID = "u." + default_claims()["sub"]


@pytest.mark.parametrize("offset", [-600, 600], ids=["iat-10min-early", "iat-10min-late"])
def test_iat_is_not_judged(keys_source, offset) -> None:
    token = make_token(claims=claims(iat=NOW + offset))
    with pytest.raises(org.ProofExpired):
        org.verify_org_join_proof(token, NOW, issuer=ISSUER, keys=keys_source)

    principal = verify(token, keys_source, expected_uid=UID)
    assert principal.uid == UID
    assert principal.issuer == ISSUER


@pytest.mark.parametrize(
    ("token_kw", "error"),
    [
        ({"claims": claims(aud="other")}, org.ProofInvalid),
        ({"claims": claims(iss="https://elsewhere.example.test")}, org.ProofInvalid),
        ({"key": "other"}, org.ProofInvalid),
        ({"claims": claims(exp=NOW - 1)}, org.ProofExpired),
    ],
    ids=["wrong-aud", "wrong-iss", "wrong-signature", "expired"],
)
def test_other_checks_still_refuse(keys_source, token_kw, error) -> None:
    token = make_token(**token_kw)
    with pytest.raises(error):
        verify(token, keys_source)


def test_expected_uid_mismatch_is_refused(keys_source) -> None:
    with pytest.raises(org.PrincipalMismatch):
        verify(make_token(), keys_source, expected_uid="u.0a0b0c0d-1e1f-4a2b-8c3d-4e5f6a7b8c9d")
