"""Make the published test vectors of the sidecar's sealing from the text of its contract alone.

``contract/sidecar-tailcat/dm-seal.md`` gives the inputs and the results, and the Go tests
open those results. This is a second implementation, with another library.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import pytest

CONTRACT = Path(__file__).resolve().parents[4] / "contract/sidecar-tailcat/dm-seal.md"
DEVICES = {"a": (1, 2), "b": (3, 4)}
FIELDS = ("senderUid", "recipientUid", "senderDeviceId", "recipientDeviceId", "messageId", "conversationId", "digest")


def private(number: int) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(bytes([number]) * 32)


def public(number: int) -> str:
    raw = private(number).public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return f"nodekey:{raw.hex()}"


def encoded(*values: str) -> bytes:
    return b"".join(len(value.encode()).to_bytes(4, "big") + value.encode() for value in values)


def sealed(purpose: str, sender: str, opener: str, binding: dict, payload: bytes, salt: int, nonce: int) -> str:
    own, peer = DEVICES[sender], DEVICES[opener]
    secret = b"".join(private(mine).exchange(private(other).public_key()) for mine, other in zip(own, peer, strict=True))
    salt_bytes, nonce_bytes = bytes([salt]) * 32, bytes([nonce]) * 12
    key = HKDF(hashes.SHA256(), 32, salt_bytes, f"mobe-tailcat/dm/v1/{purpose}".encode()).derive(secret)
    authenticated = encoded("tn", "org", "r1", "1", sender, *map(public, own), opener, *map(public, peer))
    plain = encoded(*(binding[name] for name in FIELDS)) + payload
    box = AESGCM(key).encrypt(nonce_bytes, plain, authenticated)
    return base64.urlsafe_b64encode(salt_bytes + nonce_bytes + box).rstrip(b"=").decode()


@pytest.mark.parametrize(("place", "purpose", "sender", "opener", "payload", "salt", "nonce"), [
    (0, "body", "a", "b", b"abc", 5, 6), (1, "receipt", "b", "a", b"", 7, 8), (2, "device-move", "a", "b", bytes([9]) * 32, 10, 11),
])
def test_the_contract_text_gives_the_published_result(place, purpose, sender, opener, payload, salt, nonce) -> None:
    lines = CONTRACT.read_text(encoding="utf-8").partition("## Synthetic vectors")[2].splitlines()
    message, move = (json.loads(line) for line in lines if line.startswith("{"))
    results = [line for line in lines if len(line) > 200 and line.replace("-", "").replace("_", "").isalnum()]
    binding = move if purpose == "device-move" else message
    assert [line for line in lines if line.startswith("nodekey:")] == [public(number) for number in (1, 2, 3, 4)]
    assert binding["digest"] == hashlib.sha256(payload or b"abc").hexdigest()
    assert len(results) == 3
    assert sealed(purpose, sender, opener, binding, payload, salt, nonce) == results[place]
