"""Write the shared rows of the signed device list from their definitions here.

Usage, with a test ``MOBE_HOME``::

    uv run --no-sync python contract/fixtures/signed-roster/reissue.py > contract/fixtures/signed-roster/rows.json

Every key is synthetic: its seed is the SHA-256 of a label under ``SEED_PREFIX``
and nothing trusts it.  A refused row breaks one rule only and, unless the rule
is about the signer or the signature, carries a valid signature, so no other
check can refuse it first.  The Python tests fail when the output differs from
``rows.json``.
"""

import base64
import hashlib
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.domain.cells.kinds.org.signed_roster import encode_row, sign_row

SEED_PREFIX = "mobe-signed-roster-test/"
PURPOSE = "mobe-org-roster-row-v1"
ORG = "group-12345678-1234-4234-8234-123456789abc"
SPACES = ["12345678-1234-4234-8234-123456789abc", "6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b"]
LABELS = ("owner-1", "owner-2", "outsider", "laptop")


def seed(label):
    return hashlib.sha256((SEED_PREFIX + label).encode()).digest()


def public(label):
    key = Ed25519PrivateKey.from_private_bytes(seed(label)).public_key()
    return base64.b64encode(key.public_bytes_raw()).decode()


def node(label):
    return "nodekey:" + hashlib.sha256((SEED_PREFIX + "node/" + label).encode()).hexdigest()


def row(signer="owner-1", **changes):
    return {
        "v": 1,
        "org": ORG,
        "device": "laptop",
        "uid": "u-1",
        "deviceUid": "0123456789abcdef0123456789abcdef",
        "masterPublic": node("laptop/master"),
        "serverPublic": node("laptop/server"),
        "signingPublic": public("laptop"),
        "spaces": SPACES,
        "state": "active",
        "join": 1,
        "n": 1,
        "signer": public(signer),
    } | changes


EMPTY = {"uid": None, "deviceUid": None, "signingPublic": None, "spaces": []}
NO_NODES = {"masterPublic": None, "serverPublic": None}
GOOD = {
    "first": row(),
    "changed": row(n=2, spaces=SPACES[:1]),
    "changed-by-second-signer": row("owner-2", n=2, spaces=[]),
    "active-high-n": row("owner-2", n=9),
    "removed": row(n=3, state="device-removed"),
    "removed-by-second-signer": row("owner-2", n=3, state="device-removed"),
    "person-removed": row(n=4, state="member-removed"),
    "device-removed-high-n": row("owner-2", n=8, state="device-removed"),
    "rejoined": row(join=2, n=4),
    "removed-again": row(join=2, n=5, state="device-removed"),
    "member-without-account": row(
        device="phone", masterPublic=node("phone/master"), serverPublic=node("phone/server"), **EMPTY
    ),
    "removed-without-earlier-row": row(device="tablet", state="device-removed", **EMPTY, **NO_NODES),
    "text-is-not-escaped": row(device="d<&>\u2028\u8bbe\u5907\U0001f600\"\\/\n"),
    "largest-numbers": row(device="largest", join=2**53 - 1, n=2**53 - 1),
}
MERGES = {
    "higher n wins": (["first", "changed"], ["changed"]),
    "equal n is decided by the hash": (["changed", "changed-by-second-signer"], None),
    "removed wins over a higher n": (["first", "active-high-n", "removed"], ["removed"]),
    "two removed rows have one winner": (["removed", "removed-by-second-signer"], None),
    "device removed, then person removed": (["first", "active-high-n", "removed", "person-removed"], ["person-removed"]),
    "a removed person wins over a removed device with a higher n": (
        ["active-high-n", "device-removed-high-n", "person-removed"],
        ["person-removed"],
    ),
    "a removed person wins over a higher n": (["first", "active-high-n", "person-removed"], ["person-removed"]),
    "a higher join wins over a removed person": (["active-high-n", "person-removed", "rejoined"], ["rejoined"]),
    "a higher join wins over removed": (["active-high-n", "removed", "rejoined"], ["rejoined"]),
    "removed, rejoined, removed again": (["removed", "rejoined", "removed-again"], ["removed-again"]),
    "devices are independent": (
        ["first", "member-without-account", "changed", "removed-without-earlier-row"],
        ["changed", "member-without-account", "removed-without-earlier-row"],
    ),
}
INVALID = {
    "unknown version": {"v": 2},
    "version is not a number": {"v": True},
    "unknown field": {"extra": 1},
    "empty org": {"org": ""},
    "org is null": {"org": None},
    "empty device": {"device": ""},
    "long device": {"device": "d" * 1025},
    "empty uid": {"uid": ""},
    "deviceUid without signingPublic": {"signingPublic": None},
    "signingPublic without deviceUid": {"deviceUid": None},
    "deviceUid is not lowercase hex": {"deviceUid": "0123456789ABCDEF0123456789abcdef"},
    "deviceUid has the wrong length": {"deviceUid": "0123456789abcdef"},
    "signingPublic has the wrong length": {"signingPublic": base64.b64encode(b"x" * 31).decode()},
    "signingPublic has a second spelling": {"signingPublic": "A" * 42 + "B="},
    "active without node keys": NO_NODES,
    "only one node key": {"state": "device-removed", "serverPublic": None},
    "equal node keys": {"serverPublic": node("laptop/master")},
    "masterPublic is not a node key": {"masterPublic": "nodekey:1"},
    "node key without prefix": {"serverPublic": "0" * 63 + "1"},
    "node key in uppercase": {"serverPublic": "nodekey:" + "A" * 64},
    "zero node key": {"serverPublic": "nodekey:" + "0" * 64},
    "spaces are null": {"spaces": None},
    "spaces are not sorted": {"spaces": SPACES[::-1]},
    "space repeated": {"spaces": SPACES[:1] * 2},
    "empty space": {"spaces": [""]},
    "unknown state": {"state": "paused"},
    "removed without its kind": {"state": "removed"},
    "join is zero": {"join": 0},
    "n is zero": {"n": 0},
    "n is a fraction": {"n": 1.0},
    "n is text": {"n": "1"},
    "n is too large": {"n": 2**53},
    "join is too large": {"join": 2**53},
}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def altered():
    text = compact(row())
    missing = row()
    del missing["uid"]
    yield "missing field", compact(missing).encode()
    yield "field name in another case", text.replace('"org"', '"Org"').encode()
    yield "repeated field", text.replace('"n":1', '"n":2,"n":1').encode()
    yield "text after the object", (text + "{}").encode()
    yield "not an object", ("[" + text + "]").encode()
    yield "lone surrogate", text.replace('"u-1"', '"u\\ud800"').encode()
    yield "replacement character", text.replace('"u-1"', '"u\ufffd"').encode()
    yield "invalid UTF-8", text.encode().replace(b'"u-1"', b'"u\xff"')


def sign(raw, label, purpose):
    signature = Ed25519PrivateKey.from_private_bytes(seed(label)).sign(purpose.encode() + b"\0" + raw)
    return base64.b64encode(signature).decode()


def refused():
    for name, change in INVALID.items():
        yield name, "invalid", compact(row() | change).encode(), "owner-1", PURPOSE
    for name, raw in altered():
        yield name, "invalid", raw, "owner-1", PURPOSE
    yield "another organization", "org", encode_row(row(org="group-other")), "owner-1", PURPOSE
    yield "signer is not trusted", "signer", encode_row(row("outsider")), "outsider", PURPOSE
    yield "signed by another trusted key", "signature", encode_row(row()), "owner-2", PURPOSE
    yield "signed for another purpose", "signature", encode_row(row()), "owner-1", "mobe-another-purpose-v1"


def build():
    labels = {public(label): label for label in LABELS}
    rows = {}
    for name, fields in GOOD.items():
        raw = encode_row(fields)
        signature = sign_row(raw, seed(labels[fields["signer"]]))
        rows[name] = {"row": fields, "raw": raw.decode(), "signature": base64.b64encode(signature).decode()}
    merges = []
    for name, (given, winners) in MERGES.items():
        if winners is None:
            winners = [max(given, key=lambda each: hashlib.sha256(rows[each]["raw"].encode()).digest())]
        merges.append({"name": name, "rows": given, "result": winners})
    document = {
        "purpose": PURPOSE,
        "seedPrefix": SEED_PREFIX,
        "keys": {label: public(label) for label in LABELS},
        "org": ORG,
        "trusted": [public("owner-1"), public("owner-2")],
        "rows": rows,
        "refused": [
            {
                "name": name,
                "reason": reason,
                "rawBase64": base64.b64encode(raw).decode(),
                "signature": sign(raw, label, purpose),
            }
            for name, reason, raw, label, purpose in refused()
        ],
        "merges": merges,
    }
    return json.dumps(document, indent=2) + "\n"


if __name__ == "__main__":
    print(build(), end="")
