"""Signed account and device evidence on an isolated member channel."""

from dataclasses import replace
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.conversations.direct import proofs
from mobe.core.app.composition.conversations.direct.channel import Channel, Device
from mobe.identity import UserKey
from tests.identity.provider_keys.user_key.conftest import issuer as issuer


@pytest.fixture
def evidence(issuer, tmp_path, monkeypatch):
    alice = Device("user:alice", "a", "left", "first", "first-public")
    bob = Device("user:bob", "b", "right", "second", "second-public")
    source = "user:u.ou_" + "a" * 32
    link = Channel("test", "shared", issuer.binding["iss"], source, alice, bob, None)
    app = SimpleNamespace(mobe_home=tmp_path, state_dir=tmp_path, owner="alice")
    monkeypatch.setattr(proofs.MemberProofs, "_keys", lambda self, channel: issuer.keys)
    start = int(time.time()) - 120

    def docs(change=None, revocation=None):
        base = dict(sub=source.removeprefix("user:u."), iat=start, exp=start + 600)
        binding = dict(issuer.binding, **base, name="alice", nbf=start, deviceUid="left")
        revoked = dict(issuer.revocations, **base)
        return {
            "binding": issuer.token({**binding, **(change or {})}),
            "revocations": issuer.token({**revoked, **(revocation or {})}, "mobe-user-key-revocations+jwt"),
        }

    return link, app, docs


@pytest.mark.parametrize("mismatch", [
    "sender", "owner", "other-device", "issuer", "expired", "revoked", "missing",
    "stale", "revocation-subject", "unrelated-key", "unknown-issuer", "device-replaced",
])
def test_attestation_is_bound_to_the_live_device(evidence, issuer, mismatch):
    link, app, docs = evidence
    verifier = proofs.MemberProofs(app)
    incoming = replace(link, local=link.remote, remote=link.local)
    source, proof = link.source, docs()
    verifier.confirm(incoming, source, proof)
    if mismatch == "sender":
        source = "user:u.ou_" + "b" * 32
    elif mismatch == "owner":
        proof = docs({"name": "other"})
    elif mismatch == "other-device":
        proof = docs({"deviceUid": "right"})
    elif mismatch == "issuer":
        proof = docs({"iss": "other-issuer"})
    elif mismatch == "expired":
        proof = docs({"exp": int(time.time()) - 50})
    elif mismatch == "revoked":
        proof = docs(revocation={"seq": 2, "revokedKeyIds": [issuer.binding["keyId"]]})
    elif mismatch == "missing":
        proof["binding"] = ""
    elif mismatch == "stale":
        proof = docs(revocation={"seq": 0})
    elif mismatch == "revocation-subject":
        proof = docs(revocation={"sub": "other"})
    elif mismatch == "unrelated-key":
        proof = docs({"keyId": "ed25519:" + "a" * 32})
    elif mismatch == "unknown-issuer":
        incoming = replace(incoming, issuer="not-the-issuer")
    else:
        incoming = replace(incoming, remote=replace(link.local, uid="retired"))
    with pytest.raises((ValueError, UserKey.Error)):
        verifier.confirm(incoming, source, proof)
    if mismatch == "revoked":
        with pytest.raises(ValueError, match="stale"):
            proofs.MemberProofs(app).confirm(incoming, source, docs())


def test_public_uses_only_own_verified_documents_and_rechecks_them(evidence, issuer, monkeypatch):
    link, app, docs = evidence
    requests = []
    current = dict(keyId=issuer.binding["keyId"], publicKey=issuer.binding["publicKey"], state="unbound")
    profile = SimpleNamespace(issuer=link.issuer)
    monkeypatch.setattr(proofs, "default_profile_resolver", lambda home: profile)
    monkeypatch.setattr(proofs, "signer_for", lambda _: SimpleNamespace(status=lambda: current))
    proof = docs()

    def read(home, selected, subject, key):
        requests.append((home, selected, subject, key))
        return {**proof, "unrelated": "omit"}

    monkeypatch.setattr(proofs, "_lookup", read)
    assert proofs.MemberProofs(app).public(link) == proof
    assert proofs.MemberProofs(app).public(link) == proof
    assert requests == [(app.mobe_home, profile, link.source.removeprefix("user:u."), current["keyId"])]
    profile.issuer = "another-issuer"
    with pytest.raises(ValueError):
        proofs.MemberProofs(app).public(link)
    profile.issuer = link.issuer
    current["state"] = "retired"
    with pytest.raises(ValueError):
        proofs.MemberProofs(app).public(link)
    assert len(requests) == 1
