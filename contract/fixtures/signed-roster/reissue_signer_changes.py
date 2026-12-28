"""Write the shared examples of a changed signing key from their definitions here.

Usage; it reads no file and needs only ``cryptography``::

    python contract/fixtures/signed-roster/reissue_signer_changes.py > contract/fixtures/signed-roster/signer-changes.json

The keys are synthetic and made as in ``reissue.py``.  ``chains`` are lists of
declarations, oldest first; those with ``device`` confirm other managing devices and
come last.  A refused chain breaks one rule only and, unless the
rule is about the signature, every declaration in it carries a valid signature.
"""

import base64
import hashlib
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SEED_PREFIX = "mobe-signed-roster-test/"
PURPOSE = "mobe-org-roster-signer-v1"
ORG = "group-12345678-1234-4234-8234-123456789abc"
LIMIT = 16


def private(label):
    return Ed25519PrivateKey.from_private_bytes(hashlib.sha256((SEED_PREFIX + label).encode()).digest())


def public(label):
    return base64.b64encode(private(label).public_key().public_bytes_raw()).decode()


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def change(previous, signer, **changes):
    return {"v": 1, "org": ORG, "previous": public(previous), "signer": public(signer)} | changes


def signed(raw, label, purpose=PURPOSE):
    raw = raw if isinstance(raw, str) else compact(raw)
    signature = private(label).sign(purpose.encode() + b"\0" + raw.encode())
    return {"raw": raw, "signature": base64.b64encode(signature).decode()}


def step(previous, signer):
    return signed(change(previous, signer), previous)


def vouch(previous, signer, device):
    return signed(change(previous, signer, device=device), previous)


def row(length):
    return [step(f"signer-{i}", f"signer-{i + 1}") for i in range(length)]


def build():
    first = change("owner-1", "owner-2")
    text = compact(first)
    missing = {name: value for name, value in first.items() if name != "org"}
    accepted = {
        "no change": [],
        "one change": [step("owner-1", "owner-2")],
        "two changes": [step("owner-1", "owner-2"), step("owner-2", "owner-3")],
        "the longest chain": row(LIMIT),
        "one confirmed device": [vouch("owner-1", "device-b", "b")],
        "two changes and two confirmed devices": [
            step("owner-1", "owner-2"), step("owner-2", "owner-3"),
            vouch("owner-3", "device-b", "b"), vouch("owner-3", "device-c", "c"),
        ],
    }
    refused = {
        "too many changes": row(LIMIT + 1),
        "a gap between two changes": [step("owner-1", "owner-2"), step("owner-3", "owner-4")],
        "newest first": [step("owner-2", "owner-3"), step("owner-1", "owner-2")],
        "back to an earlier key": [step("owner-1", "owner-2"), step("owner-2", "owner-1")],
        "the same key twice": [step("owner-1", "owner-1")],
        "one of two is not valid": [step("owner-1", "owner-2"), signed(change("owner-2", "owner-3"), "outsider")],
        "signed by the new key": [signed(first, "owner-2")],
        "signed by another key": [signed(first, "outsider")],
        "signed for a row": [signed(first, "owner-1", "mobe-org-roster-row-v1")],
        "another organization": [signed(first | {"org": "group-other"}, "owner-1")],
        "unknown version": [signed(first | {"v": 2}, "owner-1")],
        "unknown field": [signed(first | {"extra": 1}, "owner-1")],
        "missing field": [signed(missing, "owner-1")],
        "repeated field": [signed(text.replace('"v":1', '"v":2,"v":1'), "owner-1")],
        "field name in another case": [signed(text.replace('"org"', '"Org"'), "owner-1")],
        "signer is not a key": [signed(first | {"signer": "x"}, "owner-1")],
        "signer is null": [signed(first | {"signer": None}, "owner-1")],
        "text after the object": [signed(text + "{}", "owner-1")],
        "too large": [signed(" " * 4096 + text, "owner-1")],
        "confirmed by a confirmed device": [vouch("owner-1", "device-b", "b"), vouch("device-b", "device-c", "c")],
        "a change after a confirmed device": [vouch("owner-1", "device-b", "b"), step("owner-1", "owner-2")],
        "confirmed by the key before": [step("owner-1", "owner-2"), vouch("owner-1", "device-b", "b")],
        "two keys of one device": [vouch("owner-1", "device-b", "b"), vouch("owner-1", "device-c", "b")],
        "one key of two devices": [vouch("owner-1", "device-b", "b"), vouch("owner-1", "device-b", "c")],
        "a device with the key of the first": [vouch("owner-1", "owner-1", "b")],
        "the device is empty": [vouch("owner-1", "device-b", "")],
        "the device is null": [vouch("owner-1", "device-b", None)],
        "too many with confirmed devices": [*row(LIMIT), vouch(f"signer-{LIMIT}", "device-b", "b")],
    }
    labels = ["outsider", *(f"owner-{i}" for i in range(1, 5)), *(f"signer-{i}" for i in range(LIMIT + 2)), "device-b", "device-c"]
    document = {
        "purpose": PURPOSE,
        "seedPrefix": SEED_PREFIX,
        "keys": {label: public(label) for label in labels},
        "org": ORG,
        "accepted": [{"name": name, "chain": chain} for name, chain in accepted.items()],
        "refused": [{"name": name, "chain": chain} for name, chain in refused.items()],
    }
    return json.dumps(document, indent=2) + "\n"


if __name__ == "__main__":
    print(build(), end="")
