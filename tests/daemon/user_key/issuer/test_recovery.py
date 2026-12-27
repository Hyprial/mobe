import json
import sqlite3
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
from mobe.core.domain.cells.kinds.user.user_key.storage import database as database_module
from mobe.core.domain.cells.kinds.user.user_key.storage.signing import SigningRows
from mobe.core.edge.adapters.provider.provider_key_management import context as provider_context
from mobe.identity import ProviderKeys, UserKey
from mobe.kernel import MachineIdentity, atomic_json_write, ipc_errors

from test_login import ISSUER, OWNER, SUBJECT, _binding_token, _revocations
from tests.support.user_keys import (
    change_signing,
    current_signing,
    database,
    day,
    digest,
    drop_signing,
    OldFiles,
    signing_rows,
    signing_view,
)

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
    """A recovery copy of the current key, left behind as a file of an earlier version."""
    row = current_signing(keys.state_dir)
    path = OldFiles(keys.state_dir, keys.owner).write_copy(row, age=age)
    return row["key_id"], path


def set_aside(keys, key_id, *, age):
    change_signing(keys.state_dir, key_id, set_aside_on=day(age).isoformat())


def private_of(keys, key_id):
    return next(row["private_key"] for row in signing_rows(keys.state_dir) if row["key_id"] == key_id)


def holds_private(keys, key_id) -> bool:
    return private_of(keys, key_id) is not None


def assert_retired_without_private(keys, key_id):
    state = next(row["state"] for row in signing_rows(keys.state_dir) if row["key_id"] == key_id)
    scrubbed = not holds_private(keys, key_id)
    assert state == "retired" and scrubbed


@pytest.mark.parametrize("bad_state", ["json", "mode", "link"])
def test_unreadable_revocations_leave_current_and_backup_unchanged(tmp_path, issuer, home_and_device, bad_state):
    home, device = home_and_device
    root = tmp_path / "state"
    keys = store(root, device)
    keys.ensure()
    _, backup = seed_backup(keys, age=10)
    store(root, device, B).status()
    state = issuer_state(root)
    save_revocations(state, issuer, [])
    if bad_state == "json":
        state.path.write_text("{")
    elif bad_state == "mode":
        state.path.chmod(0o644)
    else:
        state.path.unlink()
        state.path.symlink_to(state.root / "missing")
    before = digest(root), backup.read_bytes()
    answer = ensure_login_user_key(home, root, OWNER, device, A)
    assert answer == {"state": "unavailable", "code": ipc_errors.USER_KEY_QUARANTINED}
    unchanged = (digest(root), backup.read_bytes()) == before
    assert unchanged


def test_revoked_current_and_fresher_backup_are_excluded(tmp_path, issuer, home_and_device):
    home, device = home_and_device
    root = tmp_path / "state"
    keys = store(root, device)
    older = keys.ensure()["keyId"]
    different = store(root, device, B)
    newer = different.ensure()["keyId"]
    set_aside(keys, older, age=10)
    different.status()
    keys.status()
    save_revocations(issuer_state(root), issuer, [newer])
    ensure_login_user_key(home, root, OWNER, device, A)
    assert keys.status()["keyId"] == older
    others = [row["key_id"] for row in signing_rows(root) if not row["is_current"] and row["private_key"]]
    assert others == []
    assert_retired_without_private(keys, newer)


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
    """What the database holds, and every JSON file still under this key's directory."""
    return digest(keys.state_dir), {path.relative_to(keys.root): path.read_bytes()
                                    for path in keys.root.rglob("*.json")}


def assert_signing_key_retired(keys, original):
    for row in signing_rows(keys.state_dir):
        has_revoked_private_field = row["key_id"] == original.key_id and row["private_key"] is not None
        assert not has_revoked_private_field
    stored = [database(keys.state_dir).read_bytes(), *signing_documents(keys)[1].values()]
    for data in stored:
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
    change_signing(root, saved.key_id, is_current=0, state="quarantined", set_aside_on=day(1).isoformat(),
                   machine_fingerprint="parked")
    keys.ensure()
    original = keys.load_for_signing()
    assert original.key_id != saved.key_id
    change_signing(root, saved.key_id, machine_fingerprint=A.fingerprint)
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
    previous = original.ensure()["keyId"]
    working = store(root, device, B)
    working.ensure()
    set_aside(original, previous, age=1)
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
        assert signing_view(root)["key_id"] == current.key_id
        assert_retired_without_private(working, current.key_id)
    kept = holds_private(original, previous)
    assert kept == (previous not in revoked)
    cached = issuer_state(root)
    assert cached.revocation_token() is not None
    cached.path.unlink()
    recover_startup(root, home, A, monkeypatch)
    recover_startup(root, home, B, monkeypatch)
    for path in working.root.rglob("*.json"):
        doc = json.loads(path.read_text())
        clean = doc["keyId"] not in revoked or "privateKey" not in doc
        assert clean
    still_private = [row["key_id"] for row in signing_rows(root) if row["private_key"] and row["key_id"] in revoked]
    assert still_private == []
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
    previous = original.ensure()["keyId"]
    working = store(root, device, B)
    working.ensure()
    set_aside(original, previous, age=1)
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
    scrubbed = not holds_private(original, previous)
    assert scrubbed
    record = signing_view(root)
    assert record["key_id"] == current
    assert_retired_without_private(working, current)
    if cache_deleted:
        cached.path.unlink()
    recover_startup(root, home, A, monkeypatch)
    unchanged = signing_view(root) == record
    assert unchanged
    assert ensure_binding(root, home, device, issuer, issue)["state"] == "bound"
    assert cached.revocation_token() == token
    assert working.load_for_signing().key_id not in revoked


def two_keys_and_an_old_copy(root, device):
    """One key set aside, another current, and an earlier version's copy of the first still on disk."""
    original = store(root, device)
    previous = original.ensure()["keyId"]
    row = current_signing(root)
    working = store(root, device, B)
    working.ensure()
    copy = OldFiles(root, OWNER).write_copy(row, age=1)
    return original, previous, working, copy


def test_revoked_old_copy_that_cannot_be_removed_stays_unusable_and_goes_later(
    tmp_path, issuer, home_and_device, monkeypatch,
):
    home, device = home_and_device
    root = tmp_path / "state"
    original, previous, working, saved = two_keys_and_an_old_copy(root, device)
    token = _revocations(issuer, 2, [previous])
    unlink = Path.unlink
    attempts = []

    def issue(**_):
        return {"binding": _binding_token(issuer, working.load_for_signing()), "revocations": token}

    def try_unlink(path, *args, **kwargs):
        if path == saved:
            attempts.append("unlink")
            raise PermissionError("injected")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", try_unlink)
        response = ensure_binding(root, home, device, issuer, issue)
        assert attempts and response["state"] == "bound"
        assert issuer_state(root).revocation_token() == token
        scrubbed = not holds_private(original, previous)
        assert scrubbed
    assert ensure_binding(root, home, device, issuer, issue)["state"] == "bound"
    assert issuer_state(root).revocation_token() == token
    scrubbed = not holds_private(original, previous)
    assert not saved.exists() and scrubbed


def test_revocation_the_database_cannot_take_is_not_recorded_and_is_retried(
    tmp_path, issuer, home_and_device,
):
    home, device = home_and_device
    root = tmp_path / "state"
    original, previous, working, saved = two_keys_and_an_old_copy(root, device)
    token = _revocations(issuer, 2, [previous])
    blocked = [True]

    def issue(**_):
        answer = {"binding": _binding_token(issuer, working.load_for_signing()), "revocations": token}
        if blocked:
            database(root).chmod(0o644)
        return answer

    response = ensure_binding(root, home, device, issuer, issue)
    assert response["state"] == "unbound"
    assert issuer_state(root).revocation_token() is None
    database(root).chmod(0o600)
    blocked.clear()
    assert ensure_binding(root, home, device, issuer, issue)["state"] == "bound"
    assert issuer_state(root).revocation_token() == token
    scrubbed = not holds_private(original, previous)
    assert not saved.exists() and scrubbed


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
    revoke = SigningRows.revoke
    attempted = []

    def fail_once(rows, key_ids):
        revoke(rows, key_ids)
        if not attempted:
            attempted.append(True)
            raise sqlite3.OperationalError("injected")

    monkeypatch.setattr(SigningRows, "revoke", fail_once)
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
    def fail_database(*_args, **_kwargs):
        raise OSError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(database_module, "secure_private_directory", fail_database)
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
    row = current_signing(root)
    previous = row["key_id"]
    drop_signing(root, previous)
    keys.ensure()
    saved = OldFiles(root, OWNER).write_copy(row, age=1)
    current = keys.load_for_signing()
    assert current.key_id != previous
    save_revocations(issuer_state(root), issuer, [previous])
    unlink = Path.unlink
    attempts = []

    def try_unlink(path, *args, **kwargs):
        if path == saved:
            attempts.append("unlink")
            raise OSError("injected")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", try_unlink)
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    app = signing_app(home, root)
    assert owner.local_signing_identity(app)[1][0] == current.key_id
    assert local_permit(app, device, current) is not None
    assert app._user_key_signer_for() is app._user_key_signer
    assert attempts == ["unlink"]
    assert_retired_without_private(keys, previous)
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    leaked = any(value in caplog.text
                 for value in (previous, current.key_id, current.private_key, str(home), "injected"))
    assert not leaked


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
