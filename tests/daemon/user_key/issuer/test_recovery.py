import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.app.application.onboarding.lifecycle import recovery as startup
from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.app.composition.cell_delivery import owner
from mobe.core.app.onboarding.operations import OperationService
from mobe.core.app.user_key import ipc
from mobe.core.app.user_key.issuer.login import ensure_login_binding
from mobe.core.app.user_key.issuer.state import IssuerState
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.core.edge.adapters.provider.provider_key_management import context as provider_context
from mobe.identity import ProviderKeys, UserKey
from mobe.kernel import MachineIdentity, atomic_json_write, ipc_errors

from test_login import ISSUER, OWNER, SUBJECT, _binding_token, _revocations

A = MachineIdentity("known", "test", "machine-a")
B = MachineIdentity("known", "test", "machine-b")


def store(root, device, reading=A):
    return UserKey.Store(state_dir=root, owner=OWNER, subject=SUBJECT,
                         device_uid=device.device_uid, identity=reading)


def issuer_state(root):
    return IssuerState(state_dir=root, owner=OWNER, subject=SUBJECT, issuer=ISSUER)


def save_revocations(state, issuer, ids, seq=1):
    token = _revocations(issuer, seq, ids)
    revoked = UserKey.verify_revocations(token, issuer=ISSUER, keys=issuer.keys, now=1001)
    assert state.record_revocation(revoked=revoked, revocation_token=token)
    return token


def ensure_binding(root, home, device, issuer, issue, *, reading=B):
    return ensure_login_binding(home, root, OWNER, device, issuer=ISSUER, issue_binding=issue,
                                keys=lambda: issuer.keys, subject=SUBJECT, now=1001, identity=reading)


def recover_startup(root, home, reading, monkeypatch):
    operations = OperationService.open(root / "operations")
    with monkeypatch.context() as patch:
        patch.setattr(startup, "machine_identity", lambda: reading)
        assert startup.ServingRecovery(operations=operations, home=home).run() in {
            "initialized", "already-complete",
        }


def seed_backup(keys, *, age):
    doc = keys.load_for_signing().disk()
    folder = keys.root / "quarantine" / "recovery"
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    name = (datetime.now(UTC).date() - timedelta(days=age)).strftime("%Y%m%d")
    path = folder / f"{name}-{doc['keyId'].replace(':', '-')}.json"
    path.write_text(json.dumps({**doc, "state": "quarantined"}))
    path.chmod(0o600)
    return doc["keyId"], path


@pytest.mark.parametrize("bad_state", ["json", "mode", "link"])
def test_unreadable_revocations_leave_current_and_backup_unchanged(tmp_path, issuer, home_and_device, bad_state):
    home, device = home_and_device
    root = tmp_path / "state"
    keys = store(root, device)
    keys.ensure()
    _, backup = seed_backup(keys, age=10)
    store(root, device, B).status()
    current = keys.root / "key.json"
    state = issuer_state(root)
    save_revocations(state, issuer, [])
    if bad_state == "json":
        state.path.write_text("{")
    elif bad_state == "mode":
        state.path.chmod(0o644)
    else:
        state.path.unlink()
        state.path.symlink_to(state.root / "missing")
    before = current.read_bytes(), backup.read_bytes()
    answer = ensure_login_user_key(home, root, OWNER, device, A)
    assert answer == {"state": "unavailable", "code": ipc_errors.USER_KEY_QUARANTINED}
    assert (current.read_bytes(), backup.read_bytes()) == before


def test_revoked_current_and_fresher_backup_are_excluded(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    root = tmp_path / "state"
    keys = store(root, device)
    older = keys.ensure()["keyId"]
    _, earlier_backup = seed_backup(keys, age=10)
    (keys.root / "key.json").unlink()
    different = store(root, device, B)
    newer = different.ensure()["keyId"]
    _, later_backup = seed_backup(different, age=4)
    different.status()
    keys.status()
    save_revocations(issuer_state(root), issuer, [newer])
    ensure_login_user_key(home, root, OWNER, device, A)
    assert keys.status()["keyId"] == older
    assert not earlier_backup.exists() and not later_backup.exists()
    archive = keys.root / "quarantine" / (newer.replace(":", "-") + ".json")
    record = json.loads(archive.read_text())
    assert record["state"] == "retired" and "privateKey" not in record


def initialize_issuer_home(home, root, monkeypatch):
    monkeypatch.setattr(startup, "machine_identity", lambda: A)
    operations = OperationService.open(root / "operations")
    recovery = startup.ServingRecovery(operations=operations, home=home)
    try:
        assert recovery.run() == "initialized"
    finally:
        recovery.close()
    return OperationService.open(operations.root)


@pytest.fixture
def initialized_issuer_home(tmp_path, home_and_device, monkeypatch):
    home, device = home_and_device
    root = tmp_path / "state"
    return home, device, root, initialize_issuer_home(home, root, monkeypatch)


def signing_documents(keys):
    return {path.relative_to(keys.root): path.read_bytes() for path in keys.root.rglob("*.json")}


def assert_signing_key_retired(keys, original):
    for data in signing_documents(keys).values():
        document = json.loads(data)
        has_revoked_private_field = document["keyId"] == original.key_id and "privateKey" in document
        assert not has_revoked_private_field
        contains_original_private_key = original.private_key.encode() in data
        assert not contains_original_private_key


@pytest.mark.parametrize("revoked", [False, True], ids=["retained", "retired"])
@pytest.mark.parametrize("state", ["unbound", "bound"])
@pytest.mark.parametrize("entry", ["local-login", "startup", "relogin"])
def test_interrupted_login_preserves_revocation(
    initialized_issuer_home, issuer, revoked, state, entry,
):
    home, device, root, operations = initialized_issuer_home
    keys = store(root, device)
    key_id = keys.ensure()["keyId"]
    if state == "bound":
        keys.mark_bound(key_id)
    original = keys.load_for_signing()
    seed_backup(keys, age=1)
    save_revocations(issuer_state(root), issuer, [key_id] if revoked else [])

    recovery = startup.ServingRecovery(operations=operations, home=home)
    try:
        if entry == "local-login":
            assert ensure_login_user_key(home, root, OWNER, device, A)["state"] == "unbound"
        elif entry == "startup":
            assert recovery.run() == "already-complete"
        else:
            recovery.recover_relogin(OWNER)

        if not revoked:
            retained = keys.load_for_signing()
            assert retained.key_id == key_id
            assert retained.state == state
            same_private_key = retained.private_key == original.private_key
            assert same_private_key
            return
        assert_signing_key_retired(keys, original)
        if entry == "startup":
            assert keys.status()["state"] == "retired"
            assert keys.status()["keyId"] == key_id
            with pytest.raises(UserKey.Error) as refused:
                keys.load_for_signing()
            assert refused.value.code == ipc_errors.USER_KEY_UNBOUND
        else:
            assert keys.load_for_signing().key_id != key_id
        before = signing_documents(keys)
        assert recovery.run() == "already-complete"
        unchanged = signing_documents(keys) == before
        assert unchanged
    finally:
        recovery.close()


@pytest.mark.parametrize("delayed", [False, True], ids=["immediate", "delayed"])
def test_startup_restores_an_eligible_saved_key(initialized_issuer_home, issuer, monkeypatch, delayed):
    home, device, root, operations = initialized_issuer_home
    keys = store(root, device)
    keys.ensure()
    saved = keys.load_for_signing()
    _, backup = seed_backup(keys, age=1)
    staged = backup.parent.parent / backup.name
    backup.rename(staged)
    (keys.root / "key.json").unlink()
    keys.ensure()
    original = keys.load_for_signing()
    assert original.key_id != saved.key_id
    staged.rename(backup)
    seed_backup(keys, age=0)
    save_revocations(issuer_state(root), issuer, [original.key_id])
    readings = iter((MachineIdentity("unreadable", "test", None),)) if delayed else iter(())
    monkeypatch.setattr(startup, "machine_identity", lambda: next(readings, A))
    scheduler = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler)
    try:
        assert recovery.run() == "already-complete"
        if delayed:
            scheduler.schedule.assert_called_once()
            _, generation, _, callback = scheduler.schedule.call_args.args
            scheduler.schedule.reset_mock()
            callback(generation)
        scheduler.schedule.assert_not_called()
        assert_signing_key_retired(keys, original)
        restored = keys.load_for_signing()
        assert restored.key_id == saved.key_id
        same_private_key = restored.private_key == saved.private_key
        assert same_private_key
        before = signing_documents(keys)
        assert recovery.run() == "already-complete"
        unchanged = signing_documents(keys) == before
        assert unchanged
    finally:
        recovery.close()


@pytest.mark.parametrize("entry", ["local-login", "startup", "relogin"])
def test_unavailable_revocation_snapshot_keeps_usable_key(initialized_issuer_home, issuer, entry):
    home, device, root, operations = initialized_issuer_home
    keys = store(root, device)
    key_id = keys.ensure()["keyId"]
    keys.mark_bound(key_id)
    seed_backup(keys, age=1)
    cache = issuer_state(root)
    save_revocations(cache, issuer, [])
    cache.path.write_bytes(b"{")
    before = signing_documents(keys)
    recovery = startup.ServingRecovery(operations=operations, home=home)
    try:
        if entry == "local-login":
            assert ensure_login_user_key(home, root, OWNER, device, A)["state"] == "unbound"
        elif entry == "startup":
            assert recovery.run() == "already-complete"
        else:
            recovery.recover_relogin(OWNER)
        assert keys.load_for_signing().key_id == key_id
        unchanged = signing_documents(keys) == before
        assert unchanged
    finally:
        recovery.close()


@pytest.mark.parametrize("revokes", ["current", "backup", "both", "quarantined-current"])
def test_received_revocations_survive_cache_deletion(tmp_path, issuer, home_and_device, monkeypatch, revokes):
    home, device = home_and_device
    root = tmp_path / "state"
    original = store(root, device)
    original.ensure()
    previous, saved = seed_backup(original, age=1)
    working = store(root, device, B)
    working.ensure()
    current = working.load_for_signing()
    revoked = [current.key_id] if revokes in {"current", "quarantined-current", "both"} else []
    if revokes in {"backup", "both"}:
        revoked.append(previous)

    def issue(**_):
        if revokes == "quarantined-current":
            assert original.status()["state"] == "quarantined"
        return {"binding": _binding_token(issuer, current), "revocations": _revocations(issuer, 2, revoked)}

    answer = ensure_binding(root, home, device, issuer, issue)
    assert answer["state"] == ("unbound" if current.key_id in revoked else "bound")
    if current.key_id in revoked:
        record = json.loads((working.root / "key.json").read_text())
        assert record["state"] == "retired" and "privateKey" not in record
    assert saved.exists() == (previous not in revoked)
    cached = issuer_state(root)
    assert cached.revocation_token() is not None
    cached.path.unlink()
    recover_startup(root, home, A, monkeypatch)
    recover_startup(root, home, B, monkeypatch)
    for path in working.root.rglob("*.json"):
        doc = json.loads(path.read_text())
        assert doc["keyId"] not in revoked or "privateKey" not in doc
    ensure_login_user_key(home, root, OWNER, device, B)
    assert working.load_for_signing().key_id not in revoked


class Interrupted(BaseException):
    pass


@pytest.mark.parametrize("cache_deleted", [False, True])
def test_interrupted_processing_before_cache_write_can_resume_login(
    tmp_path, issuer, home_and_device, monkeypatch, cache_deleted,
):
    home, device = home_and_device
    root = tmp_path / "state"
    original = store(root, device)
    original.ensure()
    previous, saved = seed_backup(original, age=1)
    working = store(root, device, B)
    working.ensure()
    current = working.load_for_signing().key_id
    cached = issuer_state(root)
    old_token = save_revocations(cached, issuer, [])
    revoked = [previous, current]
    token = _revocations(issuer, 2, revoked)

    def issue(**_):
        return {"binding": _binding_token(issuer, working.load_for_signing()), "revocations": token}

    def interrupt(*_, **__):
        raise Interrupted

    with monkeypatch.context() as patch:
        patch.setattr(IssuerState, "record_revocation", interrupt)
        with pytest.raises(Interrupted):
            ensure_binding(root, home, device, issuer, issue)
    assert cached.revocation_token() == old_token
    assert not saved.exists()
    record = json.loads((working.root / "key.json").read_text())
    assert record["state"] == "retired" and "privateKey" not in record
    if cache_deleted:
        cached.path.unlink()
    recover_startup(root, home, A, monkeypatch)
    assert json.loads((working.root / "key.json").read_text()) == record
    assert ensure_binding(root, home, device, issuer, issue)["state"] == "bound"
    assert cached.revocation_token() == token
    assert working.load_for_signing().key_id not in revoked


@pytest.mark.parametrize("fault", ["unlink", "write", "both"])
def test_revoked_backup_attempts_scrub_and_unlink_independently(
    tmp_path, issuer, home_and_device, monkeypatch, fault,
):
    home, device = home_and_device
    root = tmp_path / "state"
    original = store(root, device)
    original.ensure()
    previous, saved = seed_backup(original, age=1)
    working = store(root, device, B)
    working.ensure()
    token = _revocations(issuer, 2, [previous])
    unlink = Path.unlink
    write = signing._write_key_record
    before = saved.read_bytes()
    attempts = []

    def issue(**_):
        return {"binding": _binding_token(issuer, working.load_for_signing()), "revocations": token}

    def try_unlink(path, *args, **kwargs):
        if path == saved:
            attempts.append("unlink")
            if fault in {"unlink", "both"}:
                raise PermissionError("injected")
        return unlink(path, *args, **kwargs)

    def try_write(path, document):
        if path == saved:
            assert "privateKey" not in document
            attempts.append("scrub")
            if fault in {"write", "both"}:
                raise OSError("injected")
        return write(path, document)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", try_unlink)
        patch.setattr(signing, "_write_key_record", try_write)
        response = ensure_binding(root, home, device, issuer, issue)
        assert attempts == ["scrub", "unlink"]
        if fault == "both":
            assert response["state"] == "unbound"
            assert issuer_state(root).revocation_token() is None
            assert saved.read_bytes() == before
        else:
            assert response["state"] == "bound"
            assert issuer_state(root).revocation_token() == token
            if fault == "unlink":
                assert "privateKey" not in json.loads(saved.read_text())
            else:
                assert not saved.exists()
    assert ensure_binding(root, home, device, issuer, issue)["state"] == "bound"
    assert issuer_state(root).revocation_token() == token
    assert not saved.exists()


class SigningApplication(SimpleNamespace, _WiringServicesMixin):
    pass


def signing_app(home, root):
    return SigningApplication(mobe_home=home, state_dir=root, owner=OWNER, user_id=SUBJECT,
                              _bound_inbox_uid=lambda: SUBJECT)


@pytest.fixture
def local_permit(monkeypatch):
    monkeypatch.setattr(owner, "read_login_generation", lambda _: 1)
    monkeypatch.setattr(owner, "selected_route_snapshot", lambda *_: ("test-route",))

    def permit(app, device, record):
        target = "user:" + SUBJECT
        selection = SimpleNamespace(adapter="test", route="test-route")
        receiver = SimpleNamespace(
            local_selection=lambda _: selection,
            registry=SimpleNamespace(signing_key=lambda *_: record.public_key),
            holds_local_selection=lambda *_: True,
        )
        delivery = SimpleNamespace(
            app=app, receiver=receiver, device="d." + device.device_uid,
            runtime=SimpleNamespace(identity=SimpleNamespace(authority=target)),
            _installed=lambda: True, _cell=lambda: object(),
        )
        return owner.OwnerDeviceDelivery.local_copy_permit(delivery, target)

    return permit


def assert_shared_revocation(app, device, keys, original, local_permit):
    with pytest.raises(UserKey.Error) as refused:
        owner.local_signing_identity(app)
    assert refused.value.code == ipc_errors.USER_KEY_UNBOUND
    assert local_permit(app, device, original) is None
    assert ipc.handle("userKey.status", app, {}, trusted_message_origin="ipc")["state"] == "retired"
    assert_signing_key_retired(keys, original)


@pytest.mark.parametrize("entry", ["startup", "first-use"])
def test_shared_signer_preserves_revocation(tmp_path, home_and_device, issuer, monkeypatch, local_permit, entry):
    home, device = home_and_device
    root = tmp_path / "state"
    operations = initialize_issuer_home(home, root, monkeypatch) if entry == "startup" else None
    app = signing_app(home, root)
    keys = store(root, device)
    keys.ensure()
    original = keys.load_for_signing()
    seed_backup(keys, age=1)
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    assert local_permit(app, device, original) is not None
    app = signing_app(home, root)
    save_revocations(issuer_state(root), issuer, [original.key_id])
    reading = MachineIdentity("unreadable", "test", None)
    monkeypatch.setattr(ipc, "machine_identity", lambda: reading)
    if operations is None:
        assert_shared_revocation(app, device, keys, original, local_permit)
        return
    monkeypatch.setattr(startup, "machine_identity", lambda: reading)
    scheduler = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler)
    try:
        assert recovery.run() == "already-complete"
        scheduler.schedule.assert_called_once()
        assert_shared_revocation(app, device, keys, original, local_permit)
        _, generation, _, callback = scheduler.schedule.call_args.args
        scheduler.schedule.reset_mock()
        reading = A
        callback(generation)
        scheduler.schedule.assert_not_called()
        assert_shared_revocation(app, device, keys, original, local_permit)
    finally:
        recovery.close()


@pytest.mark.parametrize("entry", ["identity", "permit", "preauthorize", "recompose", "owner-context"])
def test_shared_signer_retries_local_write(initialized_issuer_home, issuer, monkeypatch, local_permit, entry):
    home, device, root, _ = initialized_issuer_home
    app = signing_app(home, root)
    keys = store(root, device)
    keys.ensure()
    original = keys.load_for_signing()
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    if entry in {"recompose", "owner-context"}:
        assert app._user_key_signer_for().store.fingerprint == A.fingerprint
        monkeypatch.setattr(ipc, "machine_identity", lambda: B)
    save_revocations(issuer_state(root), issuer, [original.key_id])
    write = signing._write_key_record
    attempted = []

    def fail_once(path, document):
        if path == keys.root / "key.json" and document["state"] == "retired" and not attempted:
            attempted.append(True)
            raise OSError("injected")
        return write(path, document)

    monkeypatch.setattr(signing, "_write_key_record", fail_once)
    if entry == "permit":
        denied = local_permit(app, device, original) is None
        assert denied
    elif entry == "owner-context":
        with pytest.raises(ProviderKeys.Error) as refused:
            provider_context.owner_context(app)
        assert refused.value.code == ipc_errors.PROVIDER_STORE_UNAVAILABLE
    elif entry == "preauthorize":
        with pytest.raises(UserKey.Error) as refused:
            ipc.preauthorize("userKey.sign", app, {}, trusted_message_origin="worker")
        assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    else:
        with pytest.raises(UserKey.Error) as refused:
            owner.local_signing_identity(app)
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
    assert attempted
    assert getattr(app, "_user_key_signer", None) is None
    assert_shared_revocation(app, device, keys, original, local_permit)


def test_shared_signer_retries_local_read(initialized_issuer_home, issuer, monkeypatch):
    home, device, root, _ = initialized_issuer_home
    app = signing_app(home, root)
    keys = store(root, device)
    keys.ensure()
    original = keys.load_for_signing()
    save_revocations(issuer_state(root), issuer, [original.key_id])
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    read = signing.read_private_file

    def fail_current(path, **kwargs):
        if path == keys.root / "key.json":
            raise OSError("injected")
        return read(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(signing, "read_private_file", fail_current)
        with pytest.raises(UserKey.Error) as refused:
            app._user_key_signer_for()
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
    assert getattr(app, "_user_key_signer", None) is None
    assert ipc.handle("userKey.status", app, {}, trusted_message_origin="ipc")["state"] == "retired"
    assert_signing_key_retired(keys, original)


def test_shared_signer_keeps_usable_key(initialized_issuer_home, issuer, monkeypatch, caplog, local_permit):
    home, device, root, _ = initialized_issuer_home
    keys = store(root, device)
    keys.ensure()
    previous, saved = seed_backup(keys, age=1)
    staged = saved.parent.parent / saved.name
    saved.rename(staged)
    (keys.root / "key.json").unlink()
    keys.ensure()
    staged.rename(saved)
    current = keys.load_for_signing()
    assert current.key_id != previous
    save_revocations(issuer_state(root), issuer, [previous])
    write = signing._write_key_record
    unlink = Path.unlink
    attempts = []

    def try_write(path, document):
        if path == saved:
            attempts.append("scrub")
            raise OSError("injected")
        return write(path, document)

    def try_unlink(path, *args, **kwargs):
        if path == saved:
            attempts.append("unlink")
            raise OSError("injected")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(signing, "_write_key_record", try_write)
    monkeypatch.setattr(Path, "unlink", try_unlink)
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    app = signing_app(home, root)
    assert owner.local_signing_identity(app)[1][0] == current.key_id
    assert local_permit(app, device, current) is not None
    assert app._user_key_signer_for() is app._user_key_signer
    assert attempts == ["scrub", "unlink"]
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert all(value not in caplog.text for value in (previous, current.key_id, current.private_key, str(home), "injected"))


@pytest.mark.parametrize("snapshot", ["empty", "unreadable", "invalid", "missing", "invalid-issuer", "other-issuer"])
def test_shared_signer_preserves_usable_key(initialized_issuer_home, issuer, monkeypatch, local_permit, snapshot):
    home, device, root, _ = initialized_issuer_home
    keys = store(root, device)
    keys.ensure()
    original = keys.load_for_signing()
    seed_backup(keys, age=1)
    state = issuer_state(root)
    if snapshot != "missing":
        save_revocations(state, issuer, [] if snapshot == "empty" else [original.key_id])
    if snapshot == "unreadable":
        state.path.chmod(0o644)
    if snapshot == "invalid":
        state.path.write_text("{")
    if snapshot in {"invalid-issuer", "other-issuer"}:
        settings_path = home / "settings.json"
        settings = json.loads(settings_path.read_text())
        settings["identityIssuer"] = "x" * 1025 if snapshot == "invalid-issuer" else "https://other.test.invalid"
        atomic_json_write(settings_path, settings)
    before = signing_documents(keys)
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    app = signing_app(home, root)
    assert owner.local_signing_identity(app)[1][0] == original.key_id
    assert local_permit(app, device, original) is not None
    assert ipc.handle("userKey.status", app, {}, trusted_message_origin="ipc")["state"] == "unbound"
    unchanged = signing_documents(keys) == before
    assert unchanged
