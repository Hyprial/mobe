"""Shared helpers for the org-join proof port tests.

Decisions recorded here instead of inline:

* The RSA key pairs are generated once per process by ``_generate_keys`` and
  cached; ``make_token`` is a plain function (tests call it without a fixture),
  so it reads the same cache that the ``rsa_keys`` session fixture returns.
* ``make_home`` writes ``secrets/login.json`` through the public
  ``write_identity_credential`` and writes ``settings.json`` directly as JSON
  (the settings writers need the identity transaction lock).
* Helpers live here, not in ``conftest``: a bare ``from conftest import`` binds
  whichever ``conftest`` module the full run imported first, so tests import
  this module relatively.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mobe.identity import IdentityCredential, write_identity_credential

ISSUER = "https://issuer.example.test"
NOW = 1_800_000_000.0
CLIENT_ID = "mobe"
REFRESH_TOKEN = "test-refresh-not-a-secret"

_KEY_BITS = {"primary": 2048, "other": 2048, "small": 1024}
_KIDS = {"primary": "kid-primary", "other": "kid-other", "small": "kid-small"}
_CACHE: dict = {}


def _generate_keys() -> dict:
    if not _CACHE:
        for name, bits in _KEY_BITS.items():
            _CACHE[name] = rsa.generate_private_key(public_exponent=65537, key_size=bits)
        _CACHE["kid"] = dict(_KIDS)
    return _CACHE



def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def sign_rs256(private_key, signing_input: bytes) -> bytes:
    return private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())


def default_claims() -> dict:
    return {
        "iss": ISSUER,
        "sub": "6f1c2d3e-4a5b-4c6d-8e9f-0a1b2c3d4e5f",
        "aud": CLIENT_ID,
        "iat": NOW - 5,
        "exp": NOW + 36000,
        "acr": {"values": ["pwd"], "time": NOW - 5},
        "preferred_username": "member",
        "at_hash": "abc",
    }


def default_header() -> dict:
    return {"alg": "RS256", "kid": "kid-primary"}


def _dump(value: dict) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def make_token(*, claims=None, header=None, key="primary", claims_json=None, header_json=None) -> str:
    header_bytes = (
        header_json
        if header_json is not None
        else _dump(default_header() if header is None else header)
    )
    claims_bytes = (
        claims_json
        if claims_json is not None
        else _dump(default_claims() if claims is None else claims)
    )
    signing_input = (b64url(header_bytes) + "." + b64url(claims_bytes)).encode("ascii")
    signature = sign_rs256(_generate_keys()[key], signing_input)
    return signing_input.decode("ascii") + "." + b64url(signature)


def make_home(
    tmp_path,
    *,
    owner="alice",
    user_id=None,
    issuer=ISSUER,
    generation=7,
    home_account=True,
) -> Path:
    """An isolated logged-in, pinned home under ``tmp_path``.

    ``login.json`` goes through the public ``write_identity_credential``;
    ``settings.json`` is written directly as JSON with the real keys.
    """

    home = Path(tmp_path) / "home"
    secrets = home / "secrets"
    secrets.mkdir(parents=True)
    os.chmod(home, 0o700)
    os.chmod(secrets, 0o700)
    uid = default_claims()["sub"] if user_id is None else user_id
    credential_path = secrets / "login.json"
    write_identity_credential(
        IdentityCredential(
            version=1,
            issuer=issuer,
            refresh_token=REFRESH_TOKEN,
            obtained_at="2026-12-07T00:00:00Z",
            identity_generation=generation,
        ),
        credential_path,
    )
    os.chmod(credential_path, 0o600)
    settings = {
        "identityMode": "oidc",
        "owner": owner,
        "userId": uid,
        "identityIssuer": issuer,
    }
    if home_account:
        settings["homeAccount"] = {
            "issuer": issuer.rstrip("/"),
            "userId": uid,
            "owner": owner,
        }
    settings_path = home / "settings.json"
    settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    os.chmod(settings_path, 0o600)
    return home


