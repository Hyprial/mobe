"""Write the shared examples of the connection proof from their definitions here.

Usage, with no product code imported::

    uv run --no-project --python 3.12 --with cryptography python \
        contract/fixtures/connection-proof/reissue.py > contract/fixtures/connection-proof/examples.json

Every key is synthetic: its private bytes are the clamped SHA-256 of a label under
``SEED_PREFIX`` and nothing trusts it.  The script follows the layout in
``contract/org-network/signed-roster.md`` on its own, so the Go tests compare two
implementations.
"""

import hashlib
import hmac
import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SEED_PREFIX = "mobe-connection-proof-test/"
PURPOSE = "mobe-tailcat/connection-proof/v1"
CONNECTION_KEY_INFO = b"mobe-tailcat/client-per-server/v1\0"
ORG = "group-12345678-1234-4234-8234-123456789abc"
DEVICES = {"laptop": "laptop", "desktop": "desktop-\u8bbe\u5907"}
EXAMPLES = {
    "laptop connects to desktop": ("laptop", "desktop", "nonce/1"),
    "desktop connects to laptop": ("desktop", "laptop", "nonce/2"),
}


def digest(label):
    return hashlib.sha256((SEED_PREFIX + label).encode()).digest()


def clamp(raw):
    raw = bytearray(raw)
    raw[0] &= 248
    raw[31] &= 127
    raw[31] |= 64
    return bytes(raw)


def private(label):
    return X25519PrivateKey.from_private_bytes(clamp(digest(label)))


def raw_public(key):
    return key.public_key().public_bytes_raw()


def node(key):
    return "nodekey:" + raw_public(key).hex()


def derive(secret, salt, info):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(
        secret
    )


def connection_key(master, server):
    secret = clamp(digest(master))
    info = CONNECTION_KEY_INFO + raw_public(private(server))
    return X25519PrivateKey.from_private_bytes(clamp(derive(secret, None, info)))


def example(name, connecting, accepting, nonce_label):
    nonce = digest(nonce_label)
    exchange = {
        "nonce": nonce.hex(),
        "org": ORG,
        "connectingDevice": DEVICES[connecting],
        "connectingMaster": node(private(connecting + "/master")),
        "connectingServer": node(private(connecting + "/server")),
        "acceptingDevice": DEVICES[accepting],
        "acceptingMaster": node(private(accepting + "/master")),
        "acceptingServer": node(private(accepting + "/server")),
        "connectionPublic": node(
            connection_key(connecting + "/master", accepting + "/server")
        ),
    }
    fields = [PURPOSE.encode(), nonce]
    fields += [value.encode() for field, value in exchange.items() if field != "nonce"]
    message = b"".join(len(field).to_bytes(4, "big") + field for field in fields)
    shared = private(connecting + "/master").exchange(
        private(accepting + "/server").public_key()
    )
    answer = hmac.new(
        derive(shared, nonce, PURPOSE.encode()), message, hashlib.sha256
    ).digest()
    return {
        "name": name,
        "connectingMasterLabel": connecting + "/master",
        "acceptingServerLabel": accepting + "/server",
        "exchange": exchange,
        "message": message.hex(),
        "answer": answer.hex(),
    }


def build():
    document = {
        "purpose": PURPOSE,
        "seedPrefix": SEED_PREFIX,
        "examples": [example(name, *given) for name, given in EXAMPLES.items()],
    }
    return json.dumps(document, indent=2) + "\n"


if __name__ == "__main__":
    print(build(), end="")
