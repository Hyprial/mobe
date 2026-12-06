from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.identity import HomeBinding, write_settings_identity

ISSUER = "https://issuer.example.test"
FEISHU_SUB = "ou_" + "a" * 32
UUID_SUB = "a0d68cc5-e788-468d-904e-cff865a4243e"
NOW = 1_800_000_000


@pytest.fixture(scope="module")
def signing_keys():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


def _segment(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _token(key, *, claims=None, header=None):
    headers = {"alg": "RS256", "typ": "JWT", "kid": "test-key", **(header or {})}
    body = {"iss": ISSUER, "aud": "mobe", "sub": FEISHU_SUB, "exp": NOW + 60, **(claims or {})}
    signing_input = ".".join(_segment(json.dumps(value).encode()) for value in (headers, body))
    signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_segment(signature)}"


def _verify(signing_keys, *, wrong_signer=False, claims=None, header=None):
    from mobe.core.app.identity.org_join_proof import verify_org_join_id_token

    trusted, other = signing_keys
    return verify_org_join_id_token(
        _token(other if wrong_signer else trusted, claims=claims, header=header),
        issuer=ISSUER, keys={"test-key": trusted.public_key()}, now=NOW,
    )


@pytest.mark.parametrize("sub", [FEISHU_SUB, UUID_SUB], ids=["feishu-sub", "uuid-sub"])
def test_authority_binds_only_a_verified_id_token_subject(signing_keys, sub):
    verified = _verify(signing_keys, claims={"sub": sub})
    assert verified.issuer == ISSUER
    assert verified.uid == f"u.{sub}"


@pytest.mark.parametrize(("claims", "wrong_signer", "header"), [
    ({}, True, None),
    ({"exp": NOW}, False, None),
    ({"aud": "other-client"}, False, None),
    ({"iss": ISSUER + "/"}, False, None),
    ({"sub": "unsupported-subject"}, False, None),
    ({"aud": ["mobe", "other-client"]}, False, None),
    ({}, False, {"typ": "at+jwt"}),
], ids=["wrong-signature", "expired", "wrong-audience", "other-issuer", "unsupported-sub",
        "ambiguous-audience", "access-token-type"])
def test_authority_rejects_invalid_proof_without_returning_token_material(signing_keys, claims, wrong_signer, header):
    from mobe.core.app.identity.org_join_proof import OrgJoinProofRejected

    with pytest.raises(OrgJoinProofRejected, match="^Org join identity proof rejected$"):
        _verify(signing_keys, claims=claims, wrong_signer=wrong_signer, header=header)


def test_join_proof_must_match_the_current_serving_bound_user(signing_keys, tmp_path):
    from mobe.core.app.identity.org_join_proof import OrgJoinProofRejected, require_serving_org_join_subject

    write_settings_identity(
        "local-owner", mode="oidc", issuer=ISSUER, user_id=FEISHU_SUB,
        home_account=HomeBinding(issuer=ISSUER, user_id=FEISHU_SUB, owner="local-owner"),
        mobe_home=tmp_path,
    )
    current = _verify(signing_keys)
    assert require_serving_org_join_subject(
        current, home=tmp_path, owner="local-owner", user_id=FEISHU_SUB, issuer=ISSUER,
    ) == current
    with pytest.raises(OrgJoinProofRejected):
        require_serving_org_join_subject(
            current, home=tmp_path, owner="local-owner", user_id=UUID_SUB, issuer=ISSUER,
        )
    with pytest.raises(OrgJoinProofRejected):
        require_serving_org_join_subject(
            _verify(signing_keys, claims={"sub": UUID_SUB}), home=tmp_path, owner="local-owner",
            user_id=FEISHU_SUB, issuer=ISSUER,
        )
