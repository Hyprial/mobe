"""Login binding: signing, verification, persistence, revocation, and failure."""
from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mobe.core.app.user_key.issuer import bridge
from mobe.core.app.user_key.issuer.login import (
    ensure_login_binding,
    ensure_login_user_key_and_binding,
)
from mobe.core.app.user_key.issuer.sources import owner_key_port
from mobe.core.app.user_key.issuer.state import IssuerState
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.kernel import atomic_json_write, ipc_errors, machine_identity
from mobe.identity import DeviceRecord, UserKey, write_device_record

OWNER = "alice@test.invalid"
SUBJECT = "test-sub"
ISSUER = "https://issuer.test.invalid"


def _record(home, state, device):
    ensure_login_user_key(home, state, OWNER, device)
    store = UserKey.Store(state_dir=state, owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=machine_identity())
    return store, store.load_for_signing()


def _binding_token(issuer, record, *, device_uid: str | None = None,
                   name: str = OWNER):
    return issuer.token({
        "iss": ISSUER, "aud": "mobe-user-key", "sub": SUBJECT, "name": name,
        "owner": "mobe", "keyId": record.key_id, "publicKey": record.public_key,
        "keyAlg": "Ed25519", "deviceUid": device_uid or record.device_uid,
        "iat": 1000, "nbf": 1000, "exp": 1000 + 30 * 86400, "jti": "jti",
    })


def _revocations(issuer, seq: int = 1, key_ids: list[str] | None = None):
    return issuer.token({
        "iss": ISSUER, "aud": "mobe-user-key", "sub": SUBJECT, "seq": seq,
        "revokedKeyIds": key_ids or [], "iat": 1000, "exp": 1000 + 86400,
    }, typ="mobe-user-key-revocations+jwt")


def test_login_binding_verifies_stores_and_marks_the_key_bound(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)
    observed = {}

    def issue_binding(*, device_uid, public_key, subject, sign):
        observed.update(device_uid=device_uid, public_key=public_key, subject=subject)
        proof = base64.b64decode(sign("challenge"))
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key)).verify(proof, b"challenge")
        return {"binding": _binding_token(issuer, record), "revocations": _revocations(issuer)}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=issue_binding, keys=lambda: issuer.keys,
        subject=SUBJECT, now=1001,
    )
    assert answer == {"state": "bound", "code": None}
    assert observed == {
        "device_uid": record.device_uid,
        "public_key": record.public_key,
        "subject": SUBJECT,
    }
    assert store.load_for_signing().state == "bound"
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    port = owner_key_port(state=state, keys=lambda: issuer.keys, clock=lambda: 1001)
    result = port.lookup(OWNER, record.key_id)
    assert result.state == "verified"
    assert result.public_key == record.public_key
    assert result.anchor_ref["revocationSeq"] == 1


@pytest.mark.parametrize(("start", "receipt", "expected"), [
    (999.99, 1000, "bound"),
    (1000, 1000 + 86400, "unbound"),
])
def test_login_checks_signed_documents_at_receipt(
    tmp_path, issuer, home_and_device, monkeypatch, start, receipt, expected,
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)
    now = start

    def issue_binding(**kwargs):
        nonlocal now
        now = receipt
        return {"binding": _binding_token(issuer, record), "revocations": _revocations(issuer)}

    monkeypatch.setattr(bridge, "user_key_binding", lambda *a, **kw: (issue_binding, lambda: issuer.keys))
    step = bridge.login_user_key_step(
        identity_factory=lambda: SimpleNamespace(close=lambda: None),
        profile_resolver=lambda home: SimpleNamespace(issuer=ISSUER, client_id="mobe"),
        transport=object(),
        clock=lambda: now,
    )

    assert step(home, state_dir, OWNER, device, machine_identity())["state"] == expected
    assert store.load_for_signing().state == expected


def test_login_binding_failure_stays_unbound_and_does_not_mark(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def broken(*, device_uid, public_key, subject, sign):
        return {"binding": "not-a-jwt", "revocations": _revocations(issuer)}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=broken, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )
    assert answer["state"] == "unbound"
    assert store.load_for_signing().state == "unbound"


def test_login_binding_callback_failure_is_unbound(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def unavailable(*, device_uid, public_key, subject, sign):
        raise RuntimeError("issuer bridge unavailable")

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=unavailable, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )
    assert answer["state"] == "unbound"
    assert store.load_for_signing().state == "unbound"


def test_login_binding_refuses_a_binding_for_another_device(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def other_device(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record, device_uid="other-device"),
                "revocations": _revocations(issuer)}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=other_device, keys=lambda: issuer.keys,
        subject=SUBJECT, now=1001,
    )
    assert answer["state"] == "unbound"
    assert store.load_for_signing().state == "unbound"


def test_login_binding_refuses_a_revoked_current_key(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def revoked(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record),
                "revocations": _revocations(issuer, 2, [record.key_id])}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=revoked, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )
    assert answer["state"] == "unbound"
    assert store.status()["state"] == "retired"
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert state.binding_token(record.key_id) is None


def test_login_binding_persists_revocation_and_retires_a_previous_bound_key(
    tmp_path, issuer, home_and_device
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def valid(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record), "revocations": _revocations(issuer)}

    assert ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=valid, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )["state"] == "bound"
    assert store.load_for_signing().state == "bound"

    def revoked(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record),
                "revocations": _revocations(issuer, 2, [record.key_id])}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=revoked, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )

    assert answer["state"] == "unbound"
    assert store.status()["state"] == "retired"
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert state.binding_token(record.key_id) is None
    token = state.revocation_token()
    assert token is not None
    current = UserKey.verify_revocations(token, issuer=ISSUER, keys=issuer.keys, now=1001)
    assert record.key_id in current.revoked_key_ids

    def valid_new(*, device_uid, public_key, subject, sign):
        replacement = store.load_for_signing()
        return {"binding": _binding_token(issuer, replacement),
                "revocations": _revocations(issuer, 2, [record.key_id])}

    assert ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=valid_new, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )["state"] == "bound"
    replacement = store.load_for_signing()
    assert replacement.key_id != record.key_id
    assert replacement.state == "bound"


def test_store_mark_bound_rejects_a_different_key(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)
    with pytest.raises(UserKey.Error):
        store.mark_bound("ed25519:" + "0" * 32)
    assert store.status()["state"] == "unbound"


def test_login_binding_persists_revocation_when_lookup_has_no_binding(
    tmp_path, issuer, home_and_device
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def revoked_without_binding(*, device_uid, public_key, subject, sign):
        return {"binding": None,
                "revocations": _revocations(issuer, 2, [record.key_id])}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=revoked_without_binding,
        keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )

    assert answer["state"] == "unbound"
    assert store.status()["state"] == "retired"
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert state.binding_token(record.key_id) is None
    token = state.revocation_token()
    assert token is not None
    current = UserKey.verify_revocations(token, issuer=ISSUER, keys=issuer.keys, now=1001)
    assert record.key_id in current.revoked_key_ids


def test_login_binding_preserves_the_quarantine_code(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def valid(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record), "revocations": _revocations(issuer)}

    assert ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=valid, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )["state"] == "bound"
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    state.path.chmod(0o644)
    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=valid, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )
    assert answer == {"state": "unbound", "code": ipc_errors.USER_KEY_QUARANTINED}


def test_login_binding_fails_closed_when_the_evidence_has_expired(
    tmp_path, issuer, home_and_device
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def valid(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record),
                "revocations": _revocations(issuer)}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=valid, keys=lambda: issuer.keys, subject=SUBJECT,
        now=1000 + 86400 + 1,
    )

    assert answer["state"] == "unbound"
    assert store.status()["state"] == "unbound"
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert state.binding_token(record.key_id) is None
    assert state.revocation_token() is None


def test_login_binding_refuses_a_name_claim_that_differs_from_the_owner(
    tmp_path, issuer, home_and_device
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)

    def wrong_name(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record, name="someone-else"),
                "revocations": _revocations(issuer)}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=wrong_name, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )
    assert answer["state"] == "unbound"
    assert store.load_for_signing().state == "unbound"


def test_login_binding_refuses_a_device_from_another_owner(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    store, record = _record(home, state_dir, device)
    object.__setattr__(device, "owner", "mallory@test.invalid")

    def issue_binding(*, device_uid, public_key, subject, sign):
        return {"binding": _binding_token(issuer, record), "revocations": _revocations(issuer)}

    answer = ensure_login_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=issue_binding, keys=lambda: issuer.keys, subject=SUBJECT, now=1001,
    )
    assert answer["state"] == "unbound"
    assert store.load_for_signing().state == "unbound"


def test_ensure_login_user_key_and_binding_combines_local_and_online_steps(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    answer = ensure_login_user_key_and_binding(
        home, state_dir, OWNER, device, issuer=ISSUER,
        issue_binding=lambda *, device_uid, public_key, subject, sign: {
            "binding": _binding_token(issuer, _record(home, state_dir, device)[1]),
            "revocations": _revocations(issuer),
        },
        keys=lambda: issuer.keys, now=1001, identity=machine_identity(),
    )
    assert answer["state"] == "bound"
    store, record = _record(home, state_dir, device)
    assert store.load_for_signing().state == "bound"


def test_wrapper_missing_subject_is_unavailable(tmp_path, issuer):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    atomic_json_write(home / "settings.json", {
        "owner": OWNER, "identityMode": "oidc", "identityIssuer": ISSUER,
    })
    device = DeviceRecord(
        "test-node", OWNER, "nodekey:server", "nodekey:client",
        device_uid="12345678123442348234123456789abc", name="synthetic-device",
    )
    write_device_record(home, device)
    answer = ensure_login_user_key_and_binding(
        home, tmp_path / "state", OWNER, device, issuer=ISSUER,
        issue_binding=lambda **_: {"binding": "unused", "revocations": "unused"},
        keys=lambda: issuer.keys, now=1001, identity=machine_identity(),
    )
    assert answer["state"] == "unavailable"
