"""Device-scoped confidential offers, one-use grants and exact commit receipts.

The key store performs X25519. Each directional packet uses an independent
HKDF salt. A grant is local to one endpoint lifetime and one login generation.
"""

from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import json
import secrets
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = "mobe-owner-direct/v1"
MAX_WIRE = 1_048_576


def canonical(value) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require(valid) -> None:
    if not valid:
        raise ValueError("invalid owner delivery")


def _object(data):
    value = json.loads(data)
    require(isinstance(value, dict) and canonical(value) == data)
    return value


@dataclass(frozen=True)
class Link:
    local: str
    remote: str
    pin: str
    grant: str
    generation: int
    local_uid: str
    remote_uid: str
    route: object = field(compare=False, repr=False)
    secret: bytes = field(repr=False)

    def _key(self, salt, aad):
        kdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=aad)
        return AESGCM(kdf.derive(self.secret))

    def seal(self, value):
        salt, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
        aad = canonical([VERSION, self.pin, self.local, self.remote])
        cipher = self._key(salt, aad).encrypt(nonce, canonical(value), aad)
        wire = canonical({
            "v": VERSION, "source": self.local, "pin": self.pin,
            "box": base64.b64encode(salt + nonce + cipher).decode("ascii"),
        })
        require(len(wire) <= MAX_WIRE)
        return wire

    def open(self, packet):
        require(packet["source"] == self.remote and packet["pin"] == self.pin)
        raw = base64.b64decode(packet["box"], validate=True)
        require(len(raw) >= 60)
        aad = canonical([VERSION, self.pin, self.remote, self.local])
        try:
            return _object(self._key(raw[:32], aad).decrypt(raw[32:44], raw[44:], aad))
        except InvalidTag:
            raise ValueError("unverified owner packet") from None


def packet(data):
    require(isinstance(data, bytes) and 0 < len(data) <= MAX_WIRE)
    obj = _object(data)
    require(set(obj) == {"v", "source", "pin", "box"} and obj["v"] == VERSION)
    require(all(isinstance(v, str) and v for v in obj.values()))
    return obj


class Challenges:
    """The on-wire token never identifies an account or a message."""

    def __init__(self):
        self._active = OrderedDict()
        self._lock = threading.Lock()

    def grant(self, link, offer):
        token = secrets.token_hex(32)
        with self._lock:
            if len(self._active) >= 128:
                self._active.popitem(last=False)
            self._active[token] = (time.monotonic(), link.pin, link.generation, digest(canonical(offer)))
        return token

    def consume(self, link, offer, token):
        with self._lock:
            item = self._active.pop(token, None)
        require(item is not None and time.monotonic() - item[0] < 30)
        require(item[1:] == (link.pin, link.generation, digest(canonical(offer))))

    def close(self):
        with self._lock:
            self._active.clear()
