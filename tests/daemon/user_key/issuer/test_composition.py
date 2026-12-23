import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, current_thread
from time import monotonic

import pytest

from mobe.core.app.application.onboarding.lifecycle import recovery as startup
from mobe.core.app.composition.cell_delivery import owner
from mobe.core.app.user_key import ipc
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent
from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.provider.provider_key_management import context as provider_context
from mobe.identity import ProviderKeys, UserKey, device_record_path
from mobe.kernel import MachineIdentity, ProcessFileLock, atomic_json_write, ipc_errors

from test_recovery import A, B, ISSUER, OWNER, SUBJECT, initialize_issuer_home, issuer_state, save_revocations, signing_app, store


@pytest.fixture(params=[A, MachineIdentity("absent", "test", "test-fallback")], ids=["known", "absent"])
def reading(request, monkeypatch):
    monkeypatch.setattr(ipc, "machine_identity", lambda: request.param)
    return request.param


def assert_same_file(path, original):
    unchanged = path.is_file() and path.read_bytes() == original
    assert unchanged


def nomination(device, key_id):
    return {"device": "d." + device.device_uid, "keyId": key_id, "generation": 1, "state": "active"}


def sign_event(app, device, key_id):
    identity = CellIdentity("user:u." + SUBJECT, ISSUER, "user:" + OWNER, True)
    proof = owner.signed_local_device_event(app, identity, nomination(device, key_id))
    assert DeviceEvent.read(identity, proof.wire()).key_id == key_id


def assert_already_usable(app, device, original, key_file, before):
    sign_event(app, device, original["keyId"])
    status = ipc.handle("userKey.status", app, {}, trusted_message_origin="ipc")
    assert status["state"] == ("unbound" if original["state"] == "bound" else original["state"])
    assert_same_file(key_file, before)


def refuse_read(*args, **kwargs):
    raise OSError("injected")


@pytest.mark.parametrize("missing", ["subject", "device_uid"])
@pytest.mark.parametrize("operation", ["load_for_signing", "status", "apply_revocations", "current_revocation_pending"])
def test_incomplete_store_leaves_records_unchanged(tmp_path, home_and_device, reading, missing, operation):
    _, device = home_and_device
    root = tmp_path / "state"
    keys = store(root, device, reading)
    original = keys.ensure()
    key_file = keys.root / "key.json"
    before = key_file.read_bytes()
    details = {"subject": SUBJECT, "device_uid": device.device_uid}
    details[missing] = ""
    incomplete = UserKey.Store(state_dir=root, owner=OWNER, identity=reading, **details)
    arguments = (frozenset({original["keyId"]}),) if "revocation" in operation else ()
    lock = keys.root / ".lock"
    lock.unlink()
    with pytest.raises(UserKey.Error) as refused:
        getattr(incomplete, operation)(*arguments)
    unchanged = key_file.read_bytes() == before
    assert refused.value.code == ipc_errors.USER_KEY_UNBOUND and unchanged and not lock.exists()


def test_first_read_can_recover_without_restart(tmp_path, home_and_device, monkeypatch, reading):
    home, device = home_and_device
    root = tmp_path / "state"
    app = signing_app(home, root)
    keys = store(root, device, reading)
    original = keys.ensure()
    key_file = keys.root / "key.json"
    before = key_file.read_bytes()
    lock = keys.root / ".lock"
    lock.unlink()
    with monkeypatch.context() as patch:
        patch.setattr(ipc, "read_onboarding_identity", refuse_read)
        with pytest.raises(UserKey.Error) as refused:
            owner.local_signing_identity(app)
        assert_same_file(key_file, before)
        assert refused.value.code == ipc_errors.USER_KEY_UNBOUND
        assert ipc.handle("userKey.status", app, {}, trusted_message_origin="ipc")["state"] == "unavailable"
        with pytest.raises(UserKey.Error) as relay:
            ipc.preauthorize("userKey.sign", app, {}, trusted_message_origin="worker")
        assert relay.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
        assert getattr(app, "_user_key_signer", None) is None
        assert not lock.exists() and not (keys.root / "audit.jsonl").exists()
    assert_already_usable(app, device, original, key_file, before)


@pytest.mark.parametrize("cache_matches_after_failure", [False, True], ids=["retry", "reuse"])
def test_provider_refresh_keeps_valid_signer(tmp_path, home_and_device, monkeypatch, reading, cache_matches_after_failure):
    home, device = home_and_device
    root = tmp_path / "state"
    app = signing_app(home, root)
    settings_path = home / "settings.json"
    settings = json.loads(settings_path.read_text())
    settings["providerKeys"] = {"authority": "owner-keys"}
    atomic_json_write(settings_path, settings)
    keys = store(root, device, reading)
    keys.mark_bound(keys.ensure()["keyId"])
    original = keys.status()
    key_file = keys.root / "key.json"
    before = key_file.read_bytes()
    initial = reading if cache_matches_after_failure else MachineIdentity("unreadable", "test", None)
    refresh = B if cache_matches_after_failure else reading
    with monkeypatch.context() as patch:
        patch.setattr(ipc, "machine_identity", lambda: initial)
        cached = ipc.signer_for(app)
    with monkeypatch.context() as patch:
        patch.setattr(ipc, "machine_identity", lambda: refresh)
        patch.setattr(ipc, "read_onboarding_identity", refuse_read)
        with pytest.raises(ProviderKeys.Error) as refused:
            provider_context.service_for(app)
        assert refused.value.code == ipc_errors.PROVIDER_STORE_UNAVAILABLE
        assert app._user_key_signer is cached
        assert_same_file(key_file, before)
    provider_context.service_for(app)
    assert (app._user_key_signer is cached) == cache_matches_after_failure
    assert_already_usable(app, device, original, key_file, before)


def test_late_read_failure_preserves_concurrent_signer(tmp_path, home_and_device, monkeypatch, reading):
    home, device = home_and_device
    root = tmp_path / "state"
    app = signing_app(home, root)
    keys = store(root, device, reading)
    original = keys.ensure()
    key_file = keys.root / "key.json"
    before = key_file.read_bytes()
    entered, release = Event(), Event()
    read = ipc.read_onboarding_identity
    main = current_thread()

    def overlapping_read(home):
        if current_thread() is main:
            return read(home)
        entered.set()
        assert release.wait(5)
        return refuse_read()

    monkeypatch.setattr(ipc, "read_onboarding_identity", overlapping_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        failed_read = pool.submit(ipc.signer_for, app)
        try:
            assert entered.wait(5)
            cached = ipc.signer_for(app)
        finally:
            release.set()
        incomplete = failed_read.result(timeout=5)
    assert incomplete.store.subject == ""
    with pytest.raises(UserKey.Error):
        incomplete.store.load_for_signing()
    assert app._user_key_signer is cached and ipc.signer_for(app) is cached
    assert_already_usable(app, device, original, key_file, before)


@pytest.mark.parametrize("entry", ["relogin", "device-provisioning"])
def test_composition_recovers_with_same_fingerprint(tmp_path, home_and_device, monkeypatch, reading, entry):
    home, device = home_and_device
    root = tmp_path / "state"
    app = signing_app(home, root)
    operations = initialize_issuer_home(home, root, monkeypatch) if entry == "relogin" else None
    keys = store(root, device, reading)
    original = keys.ensure()
    key_file = keys.root / "key.json"
    before = key_file.read_bytes()
    record_path = device_record_path(home)
    parked = record_path.with_suffix(".parked")
    with monkeypatch.context() as patch:
        if entry == "relogin":
            patch.setattr(ipc, "read_onboarding_identity", refuse_read)
        else:
            record_path.rename(parked)
        assert ipc.handle("userKey.status", app, {}, trusted_message_origin="ipc")["state"] == "unavailable"
        with pytest.raises(UserKey.Error) as refused:
            ipc.signer_for(app).store.load_for_signing()
        assert_same_file(key_file, before)
        assert refused.value.code == ipc_errors.USER_KEY_UNBOUND
    if operations is None:
        parked.rename(record_path)
    else:
        monkeypatch.setattr(startup, "machine_identity", lambda: reading)
        recovery = startup.ServingRecovery(operations=operations, home=home)
        try:
            recovery.recover_relogin(OWNER)
        finally:
            recovery.close()
    assert_already_usable(app, device, original, key_file, before)


def test_composition_limits_lock_wait(tmp_path, home_and_device, issuer, monkeypatch):
    home, device = home_and_device
    root = tmp_path / "state"
    app = signing_app(home, root)
    keys = store(root, device)
    original = keys.ensure()
    key_file = keys.root / "key.json"
    before = key_file.read_bytes()
    save_revocations(issuer_state(root), issuer, [issuer.key_id])
    budget = 0.12
    monkeypatch.setattr(ipc, "_REVOCATION_LOCK_BUDGET", budget, raising=False)
    locked = signing.Store.locked
    waits = []

    @contextmanager
    def capture_timeout(self, *, timeout=15.0, **kwargs):
        waits.append(timeout)
        with locked(self, timeout=min(budget, timeout), **kwargs):
            yield

    monkeypatch.setattr(signing.Store, "locked", capture_timeout)
    with ProcessFileLock(keys.root / ".lock") as held:
        held.acquire(timeout=0.0)
        started = monotonic()
        with pytest.raises(UserKey.Error) as refused:
            ipc.compose(app, machine_reading=A)
        elapsed = monotonic() - started
    assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
    assert len(waits) == 1 and waits[0] == pytest.approx(budget, abs=0.01)
    assert budget <= elapsed < 1.0
    assert getattr(app, "_user_key_signer", None) is None
    monkeypatch.setattr(ipc, "machine_identity", lambda: A)
    assert_already_usable(app, device, original, key_file, before)


@pytest.mark.parametrize("finished_at", [0.08, 0.13], ids=["within-budget", "past-budget"])
def test_composition_uses_remaining_lock_budget(tmp_path, home_and_device, issuer, monkeypatch, finished_at):
    home, device = home_and_device
    root = tmp_path / "state"
    app = signing_app(home, root)
    keys = store(root, device)
    keys.ensure()
    save_revocations(issuer_state(root), issuer, [issuer.key_id])
    ticks = iter((0.0, 0.07, finished_at))
    monkeypatch.setattr(ipc, "monotonic", lambda: next(ticks), raising=False)
    monkeypatch.setattr(ipc, "_REVOCATION_LOCK_BUDGET", 0.12, raising=False)
    waits = []

    def revocations(self, ids, *, lock_timeout=15.0):
        waits.append(lock_timeout)
        raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)

    def recheck(self, ids, *, lock_timeout=15.0):
        waits.append(lock_timeout)
        return False

    monkeypatch.setattr(signing.Store, "apply_revocations", revocations)
    monkeypatch.setattr(signing.Store, "current_revocation_pending", recheck)
    if finished_at > 0.12:
        with pytest.raises(UserKey.Error) as refused:
            ipc.compose(app, machine_reading=A)
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
        assert getattr(app, "_user_key_signer", None) is None
    else:
        assert ipc.compose(app, machine_reading=A) is app._user_key_signer
    assert waits == pytest.approx([0.12, 0.05])
