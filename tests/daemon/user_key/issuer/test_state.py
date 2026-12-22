"""Durable binding/revocation state, scope, rollback, and unsafe files."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mobe.core.app.user_key.issuer.state import MAX_BYTES, IssuerState
from mobe.kernel import ipc_errors, MachineIdentity, private_metadata_violation
from mobe.identity import UserKey

OWNER = "alice@test.invalid"
SUBJECT = "test-sub"
ISSUER = "https://issuer.test.invalid"


def binding_token(issuer, record, *, subject: str = SUBJECT, name: str = OWNER) -> str:
    return issuer.token({
        "iss": ISSUER, "aud": "mobe-user-key", "sub": subject, "name": name,
        "owner": "mobe", "keyId": record.key_id, "publicKey": record.public_key,
        "keyAlg": "Ed25519", "deviceUid": record.device_uid,
        "iat": 1000, "nbf": 1000, "exp": 1000 + 30 * 86400, "jti": "jti",
    })


def revocations(issuer, seq: int, key_ids: list[str], *, subject: str = SUBJECT):
    token = issuer.token({
        "iss": ISSUER, "aud": "mobe-user-key", "sub": subject, "seq": seq,
        "revokedKeyIds": key_ids, "iat": 1000, "exp": 1000 + 86400,
    }, typ="mobe-user-key-revocations+jwt")
    return UserKey.verify_revocations(token, issuer=ISSUER, keys=issuer.keys, now=1001), token


def record(state, issuer, record, *, token: str | None = None,
           revoked=None, revocation_token: str | None = None) -> bool:
    token = token or binding_token(issuer, record)
    if revoked is None:
        revoked, revocation_token = revocations(issuer, 1, [])
    if revocation_token is None:
        revocation_token = revoked
    return state.record(
        binding=UserKey.verify_binding(token, issuer=ISSUER, keys=issuer.keys, now=1001),
        binding_token=token, revoked=revoked, revocation_token=revocation_token,
    )


def test_state_round_trips_and_is_private(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    store = UserKey.Store(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=MachineIdentity("known", "test", "machine"))
    store.ensure()
    record_value = store.load_for_signing()
    state = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    token = binding_token(issuer, record_value)
    revoked, rev_token = revocations(issuer, 1, [])
    assert state.record(
        binding=UserKey.verify_binding(token, issuer=ISSUER, keys=issuer.keys, now=1001),
        binding_token=token, revoked=revoked, revocation_token=rev_token,
    )
    assert private_metadata_violation(Path(state.path), os.stat(state.path), mode=0o600) is None
    again = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert again.binding_token(record_value.key_id) == token
    assert again.revocation_token() == rev_token


def test_state_is_scoped_by_owner_subject_and_issuer(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    store = UserKey.Store(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=MachineIdentity("known", "test", "machine"))
    store.ensure()
    record_value = store.load_for_signing()
    one = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    two = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject="other-sub", issuer=ISSUER)
    three = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT,
                        issuer="https://other-issuer.test.invalid")
    assert len({one.path, two.path, three.path}) == 3
    assert record(one, issuer, record_value)
    other_revoked, other_token = revocations(issuer, 1, [], subject="other-sub")
    assert record(two, issuer, record_value,
                  token=binding_token(issuer, record_value, subject="other-sub"),
                  revoked=other_revoked, revocation_token=other_token)
    assert one.binding_token(record_value.key_id) is not None
    assert two.binding_token(record_value.key_id) is not None
    assert three.binding_token(record_value.key_id) is None


def test_revocation_state_rejects_rollback_and_same_sequence_changes(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    store = UserKey.Store(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=MachineIdentity("known", "test", "machine"))
    store.ensure()
    record_value = store.load_for_signing()
    state = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    other_key = "ed25519:" + "b" * 32
    first, first_token = revocations(issuer, 2, [other_key])
    token = binding_token(issuer, record_value)
    assert state.record(
        binding=UserKey.verify_binding(token, issuer=ISSUER, keys=issuer.keys, now=1001),
        binding_token=token, revoked=first, revocation_token=first_token,
    )
    older, older_token = revocations(issuer, 1, [])
    assert not record(state, issuer, record_value, token=token, revoked=older,
                      revocation_token=older_token)
    same_seq, same_token = revocations(issuer, 2, [])
    assert not record(state, issuer, record_value, token=token, revoked=same_seq,
                      revocation_token=same_token)
    subset, subset_token = revocations(issuer, 3, [])
    assert not record(state, issuer, record_value, token=token, revoked=subset,
                      revocation_token=subset_token)
    refreshed, refreshed_token = revocations(issuer, 3, [other_key])
    assert record(state, issuer, record_value, token=token, revoked=refreshed,
                  revocation_token=refreshed_token)
    assert state.binding_token(record_value.key_id) == token


def test_record_refuses_a_binding_for_an_already_revoked_key(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    store = UserKey.Store(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=MachineIdentity("known", "test", "machine"))
    store.ensure()
    record_value = store.load_for_signing()
    state = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    revoked, rev_token = revocations(issuer, 2, [record_value.key_id])
    assert not state.record(
        binding=UserKey.verify_binding(binding_token(issuer, record_value), issuer=ISSUER,
                                       keys=issuer.keys, now=1001),
        binding_token=binding_token(issuer, record_value), revoked=revoked,
        revocation_token=rev_token,
    )
    assert state.binding_token(record_value.key_id) is None


@pytest.mark.parametrize("kind", ["mode", "symlink", "oversize", "duplicate"])
def test_unsafe_or_oversize_state_files_fail_as_quarantined(tmp_path, issuer, home_and_device, kind):
    home, device = home_and_device
    store = UserKey.Store(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=MachineIdentity("known", "test", "machine"))
    store.ensure()
    record_value = store.load_for_signing()
    state = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert record(state, issuer, record_value)
    if kind == "mode":
        state.path.chmod(0o644)
    elif kind == "symlink":
        target = state.path.with_suffix(".target")
        target.write_text(state.path.read_text())
        state.path.unlink()
        state.path.symlink_to(target)
    elif kind == "oversize":
        state.path.write_bytes(b"x" * (MAX_BYTES + 1))
    else:
        raw = json.loads(state.path.read_text())
        state.path.write_text(
            json.dumps(raw).replace('"schemaVersion": 1', '"schemaVersion": 1, "schemaVersion": 1', 1)
        )
    with pytest.raises(UserKey.Error) as caught:
        state.binding_token(record_value.key_id)
    assert caught.value.code == ipc_errors.USER_KEY_QUARANTINED


def test_issuer_state_created_before_store_keeps_every_directory_private(
    tmp_path, issuer, home_and_device
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    identity = state_dir / "identity"
    identity.mkdir(mode=0o755, parents=True)
    identity.chmod(0o755)
    state_dir.chmod(0o755)
    state = IssuerState(state_dir=state_dir, owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    assert state.binding_token("ed25519:" + "a" * 32) is None
    for level in (
        state_dir,
        state_dir / "identity",
        state_dir / "identity" / "user-key-issuer",
        state.root.parent,
        state.root,
    ):
        assert private_metadata_violation(level, os.lstat(level), mode=0o700) is None
    store = UserKey.Store(state_dir=state_dir, owner=OWNER, subject=SUBJECT,
                          device_uid=device.device_uid, identity=MachineIdentity("known", "test", "machine"))
    store.ensure()
    assert store.load_for_signing().key_id


def test_state_write_cap_uses_the_pretty_bytes_that_are_written(tmp_path):
    state = IssuerState(state_dir=tmp_path / "state", owner=OWNER, subject=SUBJECT, issuer=ISSUER)
    value = state._empty()
    key_id = "ed25519:" + "a" * 32
    value["bindings"][key_id] = {
        "publicKey": "public", "deviceUid": "device", "expiresAt": 1000,
        "jwt": "x" * (MAX_BYTES - 300),
    }
    compact = json.dumps(value, separators=(",", ":")).encode()
    pretty = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
    assert len(compact) <= MAX_BYTES < len(pretty)
    with pytest.raises(UserKey.Error) as caught:
        state._save(value)
    assert caught.value.code == ipc_errors.USER_KEY_QUARANTINED
