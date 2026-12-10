"""Closed issuer requests and sanitized response validation."""
from __future__ import annotations

import pytest

from mobe.core.app.user_key.issuer.client import IssuerClient, IssuerError

KEY_ID = "ed25519:" + "a" * 32


def test_client_accepts_the_newline_separated_challenge_text():
    challenge = "mobe-user-key-binding:v1\nissuer\nsubject\ndevice\nkey\nnonce"
    client = IssuerClient(
        issuer="https://issuer.test",
        post_json=lambda *_: (200, {
            "challengeId": "c1", "challenge": challenge,
            "expiresAt": 1005, "keyId": KEY_ID,
        }),
    )
    assert client.challenge(device_uid="device", public_key="key")["challenge"] == challenge


def test_client_sends_the_expected_requests_and_accepts_closed_shapes():
    calls = []

    def post(url, body):
        calls.append((url, body))
        if url.endswith("challenge"):
            return 200, {"challengeId": "c1", "challenge": "challenge",
                         "expiresAt": 1005, "keyId": KEY_ID}
        if url.endswith("bind"):
            return 200, {"binding": "binding", "expiresAt": 1030, "keyId": KEY_ID}
        return 200, {"binding": "binding", "revocations": "revocations"}

    client = IssuerClient(issuer="https://issuer.test/", post_json=post)
    assert client.challenge(device_uid="d1", public_key="pk") == {
        "challengeId": "c1", "challenge": "challenge", "keyId": KEY_ID
    }
    assert client.bind(challenge_id="c1", proof="proof") == {
        "binding": "binding", "keyId": KEY_ID
    }
    assert client.lookup(subject="sub", key_id=KEY_ID) == {
        "binding": "binding", "revocations": "revocations"
    }
    assert calls == [
        ("https://issuer.test/api/auth/mobe/user-key/challenge",
         {"deviceUid": "d1", "publicKey": "pk"}),
        ("https://issuer.test/api/auth/mobe/user-key/bind",
         {"challengeId": "c1", "proof": "proof"}),
        ("https://issuer.test/api/auth/mobe/user-key/lookup",
         {"subject": "sub", "keyId": KEY_ID}),
    ]


@pytest.mark.parametrize("value,expected", [
    ((500, {}), "ISSUER_UNAVAILABLE"),
    ((200, []), "ISSUER_UNAVAILABLE"),
    ((200, {"challengeId": "c", "challenge": "x", "expiresAt": 1}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "x", "expiresAt": 1,
            "keyId": "rsa:bad"}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "", "challenge": "x", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "x", "expiresAt": 1,
            "keyId": KEY_ID, "extra": "x"}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\rb", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\x00b", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\tb", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\ud800b", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\x7fb", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\x85b", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
    ((200, {"challengeId": "c", "challenge": "a\u00a0b", "expiresAt": 1,
            "keyId": KEY_ID}), "ISSUER_RESPONSE_INVALID"),
])
def test_challenge_rejects_unusable_answers(value, expected):
    client = IssuerClient(issuer="https://issuer.test", post_json=lambda *_: value)
    with pytest.raises(IssuerError) as caught:
        client.challenge(device_uid="d", public_key="p")
    assert caught.value.code == expected


@pytest.mark.parametrize("value", [
    (500, {}),
    (200, {"binding": "", "expiresAt": 1, "keyId": KEY_ID}),
    (200, {"binding": "b", "expiresAt": 1, "keyId": "bad"}),
    (200, {"binding": "b", "expiresAt": 1, "keyId": KEY_ID, "extra": "x"}),
])
def test_bind_rejects_unusable_answers(value):
    client = IssuerClient(issuer="https://issuer.test", post_json=lambda *_: value)
    with pytest.raises(IssuerError):
        client.bind(challenge_id="c", proof="p")


def test_lookup_rejects_missing_or_extra_fields():
    for value in (
        {"binding": None},
        {"binding": None, "revocations": "r", "extra": "x"},
    ):
        client = IssuerClient(issuer="https://issuer.test", post_json=lambda *_: (200, value))
        with pytest.raises(IssuerError):
            client.lookup(subject="sub", key_id=KEY_ID)
