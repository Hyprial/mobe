"""The Python side of the signed device list agrees with the shared rows byte for byte."""

import base64
import hashlib
import json
import runpy
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.org.signed_roster import (
    SignedRosterError,
    encode_row,
    next_numbers,
    pair_revision,
    sign_change,
    sign_row,
    sign_statement,
    verify_changes,
    verify_row,
)

FIXTURE = Path(__file__).resolve().parents[4] / "contract/fixtures/signed-roster"
SHARED = json.loads((FIXTURE / "rows.json").read_text(encoding="utf-8"))
ROWS = SHARED["rows"]
NEXT = json.loads((FIXTURE / "next.json").read_text(encoding="utf-8"))["cases"]
PAIRS = json.loads((FIXTURE / "pair.json").read_text(encoding="utf-8"))["cases"]
CHANGES = json.loads((FIXTURE / "signer-changes.json").read_text(encoding="utf-8"))
REASONS = {
    "invalid": "^row (?!belongs|names)",
    "org": "another organization",
    "signer": "not trusted",
    "signature": "signature does not match",
}


def seed(label):
    return hashlib.sha256((SHARED["seedPrefix"] + label).encode()).digest()


def verify(raw, signature):
    return verify_row(raw, signature, SHARED["trusted"], SHARED["org"])


@pytest.mark.parametrize("name", ROWS)
def test_shared_row_has_the_same_bytes_and_signature(name):
    shared = ROWS[name]
    raw = encode_row(dict(reversed(shared["row"].items())))
    assert raw == shared["raw"].encode()
    labels = {key: label for label, key in SHARED["keys"].items()}
    signature = sign_row(raw, seed(labels[shared["row"]["signer"]]))
    assert signature == base64.b64decode(shared["signature"])
    assert verify(raw, signature) == shared["row"]


@pytest.mark.parametrize("case", SHARED["refused"], ids=lambda case: case["name"])
def test_shared_row_is_refused(case):
    with pytest.raises(SignedRosterError, match=REASONS[case["reason"]]):
        verify(base64.b64decode(case["rawBase64"]), base64.b64decode(case["signature"]))


@pytest.mark.parametrize(
    "change",
    [{"extra": 1}, {"n": 0}, {"spaces": ["b", "a"]}, {"serverPublic": None}, {"uid": "\ud800"}],
    ids=lambda change: next(iter(change)),
)
def test_encoder_refuses_a_row_that_is_not_valid(change):
    with pytest.raises(SignedRosterError):
        encode_row(ROWS["first"]["row"] | change)


def test_row_with_another_field_order_keeps_its_received_bytes():
    row = ROWS["first"]["row"]
    raw = json.dumps(dict(reversed(row.items())), indent=1).encode()
    assert raw != encode_row(row)
    assert verify(raw, sign_row(raw, seed("owner-1"))) == row


def test_signer_must_be_the_one_the_row_names():
    with pytest.raises(SignedRosterError, match="another signer"):
        sign_row(ROWS["first"]["raw"].encode(), seed("owner-2"))


def test_row_size_is_limited():
    raw = ROWS["first"]["raw"].encode()
    largest = raw + b" " * (64 * 1024 - len(raw))
    assert verify(largest, sign_row(largest, seed("owner-1"))) == ROWS["first"]["row"]
    with pytest.raises(SignedRosterError, match="too large"):
        verify(largest + b" ", b"")
    with pytest.raises(SignedRosterError, match="too large"):
        encode_row(ROWS["first"]["row"] | {"spaces": [f"{i:01000}" for i in range(70)]})


def test_deeply_nested_row_is_refused():
    with pytest.raises(SignedRosterError):
        verify(b"[" * 60000, b"")


def test_reissue_script_reproduces_the_shared_rows():
    build = runpy.run_path(str(FIXTURE / "reissue.py"))["build"]
    assert build() == (FIXTURE / "rows.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("case", NEXT, ids=lambda case: f"{case['after']}-{case['state']}-{case['admit']}")
def test_shared_next_numbers(case):
    current = ROWS[case["after"]]["row"] if case["after"] else None
    if case["next"] is None:
        with pytest.raises(SignedRosterError):
            next_numbers(current, case["state"], admit=case["admit"])
    else:
        assert list(next_numbers(current, case["state"], admit=case["admit"])) == case["next"]


def _chain(case):
    return [(step["raw"].encode(), base64.b64decode(step["signature"])) for step in case["chain"]]


@pytest.mark.parametrize("case", CHANGES["accepted"], ids=lambda case: case["name"])
def test_shared_signer_changes_are_reproduced_and_accepted(case):
    labels = {key: label for label, key in CHANGES["keys"].items()}
    keys, confirmed = verify_changes(_chain(case), CHANGES["org"])
    assert len(keys) + len(confirmed) == (len(case["chain"]) + 1 if case["chain"] else 0)
    changes = [sign_change(CHANGES["org"], new, seed(labels[old])) for old, new in zip(keys, keys[1:])]
    changes += [sign_change(CHANGES["org"], key, seed(labels[keys[-1]]), device) for device, key in confirmed.items()]
    assert changes == _chain(case)


@pytest.mark.parametrize("case", CHANGES["refused"], ids=lambda case: case["name"])
def test_shared_signer_changes_are_refused(case):
    with pytest.raises(SignedRosterError):
        verify_changes(_chain(case), CHANGES["org"])


def test_a_key_does_not_declare_itself():
    with pytest.raises(SignedRosterError):
        sign_change(CHANGES["org"], CHANGES["keys"]["owner-1"], seed("owner-1"))


def test_only_a_row_or_a_confirmation_of_another_device_is_signed_as_a_statement():
    org, new = CHANGES["org"], CHANGES["keys"]["device-b"]
    raw, signature = sign_change(org, new, seed("owner-1"), "b")
    assert sign_statement(raw, seed("owner-1")) == signature
    row = ROWS["first"]["raw"].encode()
    assert sign_statement(row, seed("owner-1")) == sign_row(row, seed("owner-1"))
    for refused in (sign_change(org, new, seed("owner-1"))[0], sign_change(org, new, seed("owner-2"), "b")[0], raw + b" ", b"{}"):
        with pytest.raises(SignedRosterError):
            sign_statement(refused, seed("owner-1"))


@pytest.mark.parametrize("case", PAIRS, ids=lambda case: "-".join(case["rows"]))
def test_shared_pairs(case):
    left, right = (ROWS[name]["row"] for name in case["rows"])
    wanted = (case["revision"], case["number"]) if case["revision"] else None
    assert pair_revision(case["space"], left, right) == pair_revision(case["space"], right, left) == wanted


def test_a_pair_keeps_its_revision_until_one_of_the_two_changes():
    left, right = ROWS["first"]["row"], ROWS["text-is-not-escaped"]["row"]
    space = left["spaces"][0]
    before = pair_revision(space, left, right)
    assert pair_revision(space, left | {"n": 9, "spaces": [space], "signer": "other"}, right) == before
    for change in ({"join": 2}, {"uid": "u-2"}, {"masterPublic": right["serverPublic"]}):
        assert pair_revision(space, left | change, right) not in (None, before)
