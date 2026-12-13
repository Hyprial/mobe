"""Synthetic issuer material for the PR 2 user-key issuer tests."""
from __future__ import annotations

import base64
import hashlib
import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from mobe.identity import DeviceRecord, write_device_record
from mobe.kernel import atomic_json_write


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


@pytest.fixture
def issuer():
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    key_id = "ed25519:" + hashlib.sha256(public).hexdigest()[:32]
    now = 1000

    def token(claims: dict, typ: str = "mobe-user-key-binding+jwt") -> str:
        header = {"alg": "RS256", "kid": "test-rsa", "typ": typ}
        content = ".".join(
            b64(json.dumps(value, separators=(",", ":")).encode())
            for value in (header, claims)
        )
        signature = signing.sign(content.encode(), padding.PKCS1v15(), hashes.SHA256())
        return content + "." + b64(signature)

    return SimpleNamespace(
        signing=signing,
        keys={"test-rsa": signing.public_key()},
        key_id=key_id,
        public=base64.b64encode(public).decode(),
        now=now,
        token=token,
    )


OWNER = "alice@test.invalid"
SUBJECT = "test-sub"
DEVICE_UID = UUID("12345678-1234-4234-8234-123456789abc").hex
ISSUER = "https://issuer.test.invalid"


@pytest.fixture
def home_and_device(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    atomic_json_write(home / "settings.json", {
        "owner": OWNER,
        "identityMode": "oidc",
        "identityIssuer": ISSUER,
        "userId": SUBJECT,
    })
    device = DeviceRecord(
        "test-node", OWNER, "nodekey:server", "nodekey:client",
        device_uid=DEVICE_UID, name="synthetic-device",
    )
    write_device_record(home, device)
    return home, device
