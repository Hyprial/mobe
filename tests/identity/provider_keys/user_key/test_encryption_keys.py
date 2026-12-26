"""X1 local-only checks. No production directory, signer or provider use."""
from __future__ import annotations

import base64
import json
import shutil
import stat
from concurrent.futures import ThreadPoolExecutor

import pytest

import mobe.identity as identity
from mobe.core.engine.interface import export_bundle
from mobe.core.domain.cells.kinds.user.user_key.storage import database as database_module
from mobe.kernel import MachineIdentity, machine_fallback_fingerprint
from tests.support.user_keys import (
    change_encryption,
    current_signing,
    database,
    digest,
    encryption_rows,
    forget_database,
    OldEncryptionFile,
    signing_rows,
)


def api():
    surface = getattr(identity, "EncryptionKey", None)
    assert surface is not None, "independent local X25519 core must exist"
    return surface


def store(tmp_path, *, kind="user", **overrides):
    fingerprint = overrides.pop("fingerprint", "machine-a")
    args = dict(state_dir=tmp_path / "state", subject="synthetic-sub" if kind == "user" else None,
                device_uid="device-a", identity=MachineIdentity("known", "test", fingerprint), kind=kind)
    args.update(overrides)
    return api().Store(**args)


def old_file(tmp_path, *, kind="user", subject="synthetic-sub", device_uid="device-a"):
    return OldEncryptionFile(tmp_path / "state", kind, subject if kind == "user" else None, device_uid)


def only_old_file(tmp_path, keys):
    keys.ensure()
    old = old_file(tmp_path)
    old.write(old.value())
    forget_database(tmp_path / "state")
    return old


def test_independent_x25519_generation_and_idempotency(tmp_path):
    keys = store(tmp_path)
    first = keys.ensure()
    assert first == keys.ensure()
    assert first["algorithm"] == "X25519"
    assert first["keyId"].startswith("x25519:")
    assert first["state"] == "local"
    second = store(tmp_path, device_uid="device-b", fingerprint="machine-b")
    assert second.ensure()["keyId"] != first["keyId"]
    other_user = store(tmp_path, subject="other-sub")
    assert other_user.ensure()["keyId"] != first["keyId"]
    state = tmp_path / "state"
    signing = identity.UserKey.Store(state_dir=state, owner="alice@test.invalid",
                                    subject="synthetic-sub", device_uid="device-a",
                                    identity=MachineIdentity("known", "test", "machine-a"))
    signing.ensure()
    as_expected = bool(len({row["locator"] for row in encryption_rows(state)}) == 3)
    assert as_expected
    as_expected = bool(len(signing_rows(state)) == 1)
    assert as_expected
    shared = current_signing(state)["private_key"] in {row["private_key"] for row in encryption_rows(state)}
    assert not shared


def test_exchange_is_x25519_and_rejects_wrong_key_id(tmp_path):
    a, b = store(tmp_path), store(tmp_path, device_uid="device-b")
    ap, bp = a.ensure(), b.ensure()
    stored = old_file(tmp_path).row()["key_id"]
    assert ap["subject"] == "synthetic-sub" and stored == ap["keyId"]
    assert "casdoorSub" not in ap
    assert a.exchange(bp["publicKey"], key_id=ap["keyId"]) == b.exchange(
        ap["publicKey"], key_id=bp["keyId"])
    with pytest.raises(identity.UserKey.Error):
        a.exchange(bp["publicKey"], key_id=bp["keyId"])
    for bad in (base64.b64encode(bytes(32)).decode(), "not-a-key", ap["publicKey"] + "="):
        with pytest.raises(identity.UserKey.Error):
            a.exchange(bad, key_id=ap["keyId"])


def test_host_key_has_no_login_owner_and_never_reuses_user_key(tmp_path):
    host = store(tmp_path, kind="host")
    before = host.ensure()
    store(tmp_path, subject="alice-sub").ensure()
    store(tmp_path, subject="bob-sub").ensure()
    assert store(tmp_path, kind="host").ensure() == before
    assert before["subject"] is None
    assert before["keyId"] != store(tmp_path).ensure()["keyId"]
    with pytest.raises(identity.UserKey.Error):
        store(tmp_path, kind="host", subject="spoofed-login-owner").ensure()


@pytest.mark.parametrize("kind,signer,accepted", [
    ("user", "owner", True), ("host", "device", True),
    ("host", "owner", False), ("user", "device", False),
    ("host", "host", False), ("user", "unknown", False),
])
def test_signer_kind_policy_is_not_signature_verification(kind, signer, accepted):
    # This policy prerequisite does NOT claim a trusted declaration was verified.
    assert api().signer_kind_allowed(kind, signer) is accepted


def test_secret_excluded_from_public_views_and_transfer(tmp_path, caplog):
    keys = store(tmp_path)
    status = keys.ensure()
    path = database(tmp_path / "state")
    private = old_file(tmp_path).row()["private_key"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert "privateKey" not in status
    leaked = private in json.dumps(keys.status())
    assert not leaked
    agent = tmp_path / "agents" / "test-agent"
    agent.mkdir(parents=True)
    (agent / "config.json").write_text("{}")
    bundle = tmp_path / "bundle"
    export_bundle(agent, bundle, owner="alice@test.invalid", actor="test-agent",
                  source_machine="test-node", created_at="2026-10-31T00:00:00Z")
    for item in bundle.rglob("*"):
        if item.is_file():
            leaked = private.encode() in item.read_bytes()
            assert not leaked
    with pytest.raises(identity.UserKey.Error) as caught:
        keys.exchange(private + "bad", key_id=status["keyId"])
    leaked = private in str(caught.value) or private in caplog.text
    assert not leaked
    assert not list(agent.rglob("key.json")) and not list(agent.rglob("keys.sqlite"))


@pytest.mark.parametrize("status", ["absent", "unreadable"])
def test_non_known_identity_keeps_existing_encryption_key(tmp_path, status):
    original = store(tmp_path, fingerprint="old-machine")
    first = original.ensure()
    before = digest(tmp_path / "state")
    current = store(
        tmp_path,
        identity=MachineIdentity(status, "linux-machine-id", None if status == "unreadable" else "new-machine"),
    )

    assert current.status()["keyId"] == first["keyId"]
    assert digest(tmp_path / "state") == before


def test_known_fallback_encryption_key_is_upgraded_without_rotation(tmp_path):
    fallback = machine_fallback_fingerprint()
    original = store(tmp_path, fingerprint=fallback)
    first = original.ensure()
    current = store(
        tmp_path,
        identity=MachineIdentity("known", "linux-machine-id", "new-machine"),
    )

    result = current.status()

    assert result["keyId"] == first["keyId"]
    machine = old_file(tmp_path).row()["machine_fingerprint"]
    assert machine == "new-machine"


def test_known_other_machine_quarantines_encryption_key_and_logs_sources(tmp_path, caplog):
    original = store(tmp_path, fingerprint="old-machine")
    original.ensure()
    current = store(
        tmp_path,
        identity=MachineIdentity("known", "linux-machine-id", "new-machine"),
    )

    assert current.status()["state"] == "quarantined"
    assert "machine identity quarantined: unknown -> linux-machine-id" in caplog.text
    assert "old-machine" not in caplog.text
    assert "new-machine" not in caplog.text
    assert "synthetic-sub" not in caplog.text
    assert "device-a" not in caplog.text


@pytest.mark.parametrize("kind", ["user", "host"])
def test_copied_fingerprint_quarantines_without_destructive_rekey(tmp_path, kind):
    keys = store(tmp_path, kind=kind)
    first = keys.ensure()
    copied = store(tmp_path, kind=kind, fingerprint="other-machine")
    assert copied.status()["state"] == "quarantined"
    before = digest(tmp_path / "state")
    for action in (copied.ensure, lambda: copied.exchange(first["publicKey"], key_id=first["keyId"])):
        with pytest.raises(identity.UserKey.Error) as caught:
            action()
        assert caught.value.code == "USER_KEY_QUARANTINED"
    assert digest(tmp_path / "state") == before
    assert keys.status()["state"] == "quarantined"


@pytest.mark.parametrize("field,value", [("deviceUid", "forged-device"),
    ("subject", "forged-sub"), ("keyKind", "host"), ("algorithm", "Ed25519"),
    ("keyId", "x25519:wrong"), ("extra", "unknown")])
def test_tampered_disk_identity_is_not_adopted(tmp_path, field, value):
    keys = store(tmp_path)
    keys.ensure()
    old = old_file(tmp_path)
    record = old.value()
    record[field] = value
    old.write(record)
    forget_database(tmp_path / "state")
    with pytest.raises(identity.UserKey.Error) as caught:
        keys.ensure()
    assert caught.value.code == "USER_KEY_QUARANTINED"
    assert not database(tmp_path / "state").exists()


def test_exchange_rejects_legacy_subject_field(tmp_path):
    keys = store(tmp_path)
    public = keys.ensure()
    old = old_file(tmp_path)
    record = old.value()
    record.pop("subject", None)
    record["casdoorSub"] = "synthetic-sub"
    old.write(record)
    forget_database(tmp_path / "state")
    with pytest.raises(identity.UserKey.Error) as caught:
        keys.exchange(public["publicKey"], key_id=public["keyId"])
    assert caught.value.code == "USER_KEY_QUARANTINED"


def test_revoked_key_does_not_exchange_or_silently_regenerate(tmp_path):
    keys = store(tmp_path)
    first = keys.ensure()
    keys.revoke()
    assert keys.status()["state"] == "revoked"
    scrubbed = old_file(tmp_path).row()["private_key"] is None
    assert scrubbed
    for action in (keys.ensure, lambda: keys.exchange(first["publicKey"], key_id=first["keyId"])):
        with pytest.raises(identity.UserKey.Error):
            action()
    assert keys.status()["keyId"] == first["keyId"]


@pytest.mark.parametrize("level", ["identity", "keys.sqlite", "encryption-keys", "key-root", "key.json"])
def test_symlinks_refused(tmp_path, level):
    keys = store(tmp_path)
    keys.ensure()
    state = tmp_path / "state"
    external = tmp_path / "outside"
    external.mkdir()
    if level in ("identity", "keys.sqlite"):
        target = {"identity": database(state).parent, "keys.sqlite": database(state)}[level]
        sentinel = external / "keys.sqlite"
    else:
        old = only_old_file(tmp_path, keys)
        target = {"encryption-keys": old.root.parent, "key-root": old.root, "key.json": old.current}[level]
        sentinel = (external / old.locator / "key.json" if level == "encryption-keys"
                    else external / "key.json")
    sentinel.parent.mkdir(exist_ok=True)
    sentinel.write_text("SENTINEL")
    if target.is_dir():
        shutil.rmtree(target)
        target.symlink_to(external, target_is_directory=True)
    else:
        target.unlink()
        target.symlink_to(sentinel)
    with pytest.raises(identity.UserKey.Error):
        keys.ensure()
    assert sentinel.read_text() == "SENTINEL"


@pytest.mark.parametrize("level,mode", [("identity", 0o755), ("keys.sqlite", 0o644),
                                        ("key-root", 0o755), ("key.json", 0o644)])
def test_unsafe_permissions_refused(tmp_path, level, mode):
    keys = store(tmp_path)
    keys.ensure()
    path = database(tmp_path / "state")
    if level in ("identity", "keys.sqlite"):
        target = path.parent if level == "identity" else path
    else:
        old = only_old_file(tmp_path, keys)
        target = old.root if level == "key-root" else old.current
    target.chmod(mode)
    with pytest.raises(identity.UserKey.Error):
        keys.status()


def test_concurrent_generation_is_single_key(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store(tmp_path).ensure()["keyId"], range(16)))
    assert len(set(results)) == 1


@pytest.mark.parametrize("field", ["privateKey", "deviceUid", "subject", "state"])
def test_duplicate_json_fields_are_not_silently_resolved(tmp_path, field):
    keys = store(tmp_path)
    keys.ensure()
    old = old_file(tmp_path)
    record = old.value()
    forget_database(tmp_path / "state")
    original = json.dumps(record)
    # Both values are individually valid: reject ambiguity, not just bad bytes.
    old.write_bytes((original.rstrip()[:-1] + "," + json.dumps(field) + ":"
                     + json.dumps(record[field]) + "}").encode())
    with pytest.raises(identity.UserKey.Error) as caught:
        keys.ensure()
    assert caught.value.code == "USER_KEY_QUARANTINED"
    leaked = record["privateKey"] in str(caught.value)
    assert not leaked


def test_a_second_name_of_the_database_neither_locks_it_out_nor_keeps_a_revoked_key(tmp_path):
    """Publishing a new database gives it a second name for a moment; a power cut can leave it."""
    keys = store(tmp_path)
    created = keys.ensure()
    private = old_file(tmp_path).row()["private_key"].encode()
    alias = tmp_path / "alias"
    alias.hardlink_to(database(tmp_path / "state"))
    present = private in alias.read_bytes()
    assert present
    assert keys.ensure() == created
    keys.revoke()
    left = private in alias.read_bytes()
    assert not left


def test_mismatched_private_key_refused(tmp_path):
    keys, other = store(tmp_path), store(tmp_path, subject="other")
    first = keys.ensure()
    other.ensure()
    state = tmp_path / "state"
    private = old_file(tmp_path, subject="other").row()["private_key"]
    change_encryption(state, first["keyId"], private_key=private)
    with pytest.raises(identity.UserKey.Error):
        keys.ensure()


def test_hardlinked_old_file_refused(tmp_path):
    keys = store(tmp_path)
    old = only_old_file(tmp_path, keys)
    alias = tmp_path / "alias"
    alias.hardlink_to(old.current)
    with pytest.raises(identity.UserKey.Error):
        keys.status()


def test_unsupported_local_store_fails_closed_without_creating_files(tmp_path, monkeypatch):
    keys = store(tmp_path)
    monkeypatch.setattr(identity.UserKey.Store, "supported", staticmethod(lambda: False))
    monkeypatch.setattr(database_module, "private_access_supported", lambda: False)
    for action in (keys.ensure, keys.status, keys.revoke):
        with pytest.raises(identity.UserKey.Error) as caught:
            action()
        assert caught.value.code == "USER_KEY_UNBOUND"
    assert not (tmp_path / "state").exists()


def test_fixture_is_local_only_not_frozen_protocol():
    from pathlib import Path
    fixture = json.loads(Path("contract/fixtures/provider-keys/encryption-keys.json").read_text())
    assert fixture["status"] == "draft-local-only"
    assert fixture["productionPublication"] is False
    assert fixture["declarationEncoding"] is None
    assert fixture["requiredSignerKind"] == {"user": "owner", "host": "device"}
