"""A signer that does not know its account may refuse, but never condemn the key."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_delivery.owner import local_signing_identity
from mobe.core.app.user_key.ipc import compose, handle, signer_for
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.identity import DeviceRecord, UserKey, read_device_record, write_device_record
from mobe.kernel import MachineIdentity, atomic_json_write, machine_fallback_fingerprint
from tests.support.user_keys import change_signing, current_signing, digest, signing_rows, signing_view

OWNER = "alice@test.invalid"
UID = "12345678123442348234123456789abc"
MACHINE = MachineIdentity("known", "test", "test-machine")
SETTINGS = {"owner": OWNER, "identityMode": "oidc", "identityIssuer": "https://issuer.example.test", "userId": "test-sub"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    from mobe.core.app.user_key import ipc

    reading = [MACHINE]
    monkeypatch.setattr(ipc, "machine_identity", lambda: reading[0])
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir(mode=0o700)
    atomic_json_write(home / "settings.json", SETTINGS)

    def device(uid):
        write_device_record(home, DeviceRecord(
            "test-node", OWNER, "nodekey:server", "nodekey:client", device_uid=uid, name=uid and "synthetic-device",
        ))

    device(UID)
    store = UserKey.Store(state_dir=state, owner=OWNER, subject="test-sub", device_uid=UID, identity=MACHINE)
    store.ensure()
    app = SimpleNamespace(mobe_home=home, state_dir=state, owner=OWNER, user_id="test-sub", node_id="test-node")
    return SimpleNamespace(app=app, home=home, state=state, store=store, device=device,
                           settings=home / "settings.json", reading=reading)


def _break(world, how):
    if how == "missing":
        world.settings.unlink()
    elif how == "damaged":
        world.settings.write_text("{")
    else:
        world.device(None)


def _repair(world):
    atomic_json_write(world.settings, SETTINGS)
    world.device(UID)


def _files(world):
    """Digest and write time of every file under the state root: database, lock and audit files included."""
    return {str(path.relative_to(world.state)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
            for path in world.state.rglob("*") if path.is_file()}


def _refused(world):
    with pytest.raises(UserKey.Error) as refused:
        local_signing_identity(world.app)
    assert refused.value.code == "USER_KEY_UNBOUND"
    assert "try again" in str(refused.value)


@pytest.mark.parametrize("how", ["missing", "damaged", "no-device-uid"])
def test_a_start_without_a_readable_account_recovers_without_a_restart(world, how):
    before = digest(world.state)
    _break(world, how)
    compose(world.app)
    _refused(world)
    assert digest(world.state) == before
    _repair(world)
    device, (_, public, _) = local_signing_identity(world.app)
    assert device == "d." + UID and public == signing_view(world.state)["public_key"]
    assert signer_for(world.app) is signer_for(world.app)
    assert digest(world.state) == before


def test_a_permanently_unreadable_account_keeps_refusing_and_changes_nothing(world):
    before = digest(world.state)
    _break(world, "damaged")
    for _ in range(5):
        _refused(world)
        assert handle("userKey.status", world.app, {}, trusted_message_origin="ipc")["state"] == "unavailable"
    assert digest(world.state) == before
    count = len(signing_rows(world.state))
    assert count == 1


def test_a_complete_signer_stays_cached_while_the_account_is_unreadable(world):
    signer = compose(world.app)
    _break(world, "damaged")
    assert signer_for(world.app) is signer
    assert local_signing_identity(world.app)[0] == "d." + UID


@pytest.mark.parametrize("change", ["account", "device"])
def test_the_key_of_another_account_or_device_is_still_quarantined(world, change):
    if change == "account":
        atomic_json_write(world.settings, {**SETTINGS, "userId": "other-sub"})
    else:
        world.device("f2345678123442348234123456789abc")
    with pytest.raises(UserKey.Error) as refused:
        local_signing_identity(world.app)
    assert refused.value.code == "USER_KEY_QUARANTINED"
    assert signing_view(world.state)["state"] == "quarantined"


@pytest.mark.parametrize("field", ["subject", "device_uid", "machine-unreadable"])
@pytest.mark.parametrize("operation", ["status", "load_for_signing", "mark_bound", "apply_revocations", "ensure"])
def test_no_store_operation_writes_without_a_complete_identity(world, field, operation):
    before = digest(world.state)
    if field == "machine-unreadable":
        world.store.fingerprint, world.store.identity_status = None, "unreadable"
    else:
        setattr(world.store, field, "")
    key_id = signing_view(world.state)["key_id"]
    arguments = {"mark_bound": (key_id,), "apply_revocations": (frozenset({key_id}),)}.get(operation, ())
    try:
        getattr(world.store, operation)(*arguments)
    except UserKey.Error as refused:
        assert refused.code != "USER_KEY_QUARANTINED"
    else:
        assert field == "machine-unreadable"
    if field == "machine-unreadable" and arguments:
        assert signing_view(world.state)["state"] != "quarantined"
    else:
        assert digest(world.state) == before


def test_a_new_login_restores_a_key_that_was_already_quarantined(world):
    old = signing_view(world.state)
    change_signing(world.state, old["key_id"], state="quarantined")
    ensure_login_user_key(world.home, world.state, OWNER, read_device_record(world.home), identity=MACHINE)
    _, (_, public, _) = local_signing_identity(world.app)
    assert public == old["public_key"]


NEW_UID = "f2345678123442348234123456789abc"


def _set_up_again(world):
    """The same account sets this device up again: a new device uid and a new key, as recovery does."""
    world.device(NEW_UID)
    UserKey.Store(state_dir=world.state, owner=OWNER, subject="test-sub", device_uid=NEW_UID,
                  identity=MACHINE).ensure()
    record = signing_view(world.state)
    assert record["device_uid"] == NEW_UID and record["state"] == "unbound"
    return digest(world.state)


def _status(world):
    return handle("userKey.status", world.app, {}, trusted_message_origin="ipc")


def test_a_cached_signer_from_before_the_device_was_set_up_again_does_not_condemn_the_new_key(world):
    compose(world.app)
    fresh = _set_up_again(world)
    with pytest.raises(UserKey.Error) as refused:
        _status(world)
    assert refused.value.code == "USER_KEY_UNBOUND" and "try again" in str(refused.value)
    assert digest(world.state) == fresh
    assert _status(world)["state"] == "unbound"
    assert signer_for(world.app).store.device_uid == NEW_UID
    assert digest(world.state) == fresh


def test_a_late_signer_neither_condemns_the_new_key_nor_replaces_the_newer_signer(world, monkeypatch):
    import threading

    from mobe.core.app.user_key import ipc

    read, paused, release, outcome = ipc.read_onboarding_identity, threading.Event(), threading.Event(), []

    def reading(home):
        found = read(home)
        if threading.current_thread().name == "late":
            paused.set()
            assert release.wait(10)
        return found

    monkeypatch.setattr(ipc, "read_onboarding_identity", reading)

    def late():
        try:
            outcome.append(_status(world))
        except UserKey.Error as error:
            outcome.append(error.code)

    worker = threading.Thread(target=late, name="late")
    worker.start()
    assert paused.wait(10)
    fresh = _set_up_again(world)
    assert _status(world)["state"] == "unbound"
    newer = signer_for(world.app)
    release.set()
    worker.join(10)
    assert outcome == ["USER_KEY_UNBOUND"]
    assert digest(world.state) == fresh
    assert signer_for(world.app) is newer and newer.store.device_uid == NEW_UID
    assert _status(world)["state"] == "unbound"


@pytest.mark.parametrize("start", ["empty", "refresh"])
def test_a_late_signer_is_not_kept_after_the_cache_was_cleared(world, monkeypatch, start):
    import threading

    from mobe.core.app.user_key import ipc

    if start == "refresh":
        world.reading[0] = MachineIdentity("unreadable", "test", None)
        compose(world.app)
        world.reading[0] = MACHINE
    read, paused, release = ipc.read_onboarding_identity, threading.Event(), threading.Event()

    def reading(home):
        found = read(home)
        if threading.current_thread().name == "late":
            paused.set()
            assert release.wait(10)
        return found

    monkeypatch.setattr(ipc, "read_onboarding_identity", reading)
    late = []
    worker = threading.Thread(target=lambda: late.append(signer_for(world.app)), name="late")
    worker.start()
    assert paused.wait(10)
    assert _status(world)["state"] == "unbound"
    fresh = _set_up_again(world)
    with pytest.raises(UserKey.Error) as refused:
        _status(world)
    assert refused.value.code == "USER_KEY_UNBOUND" and world.app._user_key_signer is None
    release.set()
    worker.join(10)
    assert [signer.store.device_uid for signer in late] == [UID]
    assert _status(world)["state"] == "unbound"
    assert signer_for(world.app).store.device_uid == NEW_UID
    assert digest(world.state) == fresh


def test_a_late_signer_is_not_kept_after_revocations_could_not_be_applied(world, monkeypatch):
    import threading

    from mobe.core.app.user_key import ipc

    apply, paused, release = ipc._apply_cached_revocations, threading.Event(), threading.Event()

    def applying(store, issuer):
        if threading.current_thread().name == "late":
            apply(store, issuer)
            paused.set()
            assert release.wait(10)
            return
        raise UserKey.Error("USER_KEY_QUARANTINED")

    monkeypatch.setattr(ipc, "_apply_cached_revocations", applying)
    late = []
    worker = threading.Thread(target=lambda: late.append(signer_for(world.app)), name="late")
    worker.start()
    assert paused.wait(10)
    with pytest.raises(UserKey.Error):
        signer_for(world.app)
    release.set()
    worker.join(10)
    assert len(late) == 1 and world.app._user_key_signer is None
    monkeypatch.setattr(ipc, "_apply_cached_revocations", apply)
    assert signer_for(world.app) is signer_for(world.app) is not late[0]


def test_a_signer_cached_before_a_revocation_stops_signing_at_once(world):
    key_id = signing_view(world.state)["key_id"]
    world.store.mark_bound(key_id)
    signer = signer_for(world.app)
    signer.enabled = True
    signer.trust = lambda record: UserKey.Trust(record.public_key, signer.clock() + 3600, 1)
    assert signer.signing_key("test/sign").private_key
    assert local_signing_identity(world.app)
    world.store.apply_revocations(frozenset({key_id}))
    assert signer_for(world.app) is signer
    for sign in (lambda: signer.signing_key("test/sign"), lambda: local_signing_identity(world.app)):
        with pytest.raises(UserKey.Error) as refused:
            sign()
        assert refused.value.code == "USER_KEY_UNBOUND"
    state, scrubbed = signing_view(world.state)["state"], current_signing(world.state)["private_key"] is None
    assert state == "retired" and scrubbed


def test_a_key_of_another_machine_is_still_quarantined(world):
    change_signing(world.state, signing_view(world.state)["key_id"], machine_fingerprint="another-machine")
    with pytest.raises(UserKey.Error) as refused:
        local_signing_identity(world.app)
    assert refused.value.code == "USER_KEY_QUARANTINED"
    assert signing_view(world.state)["state"] == "quarantined"


def _commit(signer):
    from mobe.core.app.user_key.policy import Caller

    with pytest.raises(UserKey.Error):
        signer.sign("orgfs.commit-as-user", {}, Caller("daemon", "daemon", frozenset()))


def test_the_rate_count_belongs_to_the_daemon_not_to_one_signer(world):
    _break(world, "damaged")
    for _ in range(2):
        _commit(signer_for(world.app))
    _repair(world)
    signer = signer_for(world.app)
    assert signer.limiter.internal_commits == 2
    _commit(signer)
    assert signer_for(world.app).limiter.internal_commits == 3


def test_two_first_calls_at_once_share_one_count(world):
    import threading

    start, signers = threading.Barrier(2), []

    def first():
        start.wait()
        signers.append(compose(world.app))

    workers = [threading.Thread(target=first) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(10)
    assert len(signers) == 2 and signers[0].limiter is signers[1].limiter
    assert signer_for(world.app).limiter is signers[0].limiter


UNREADABLE = MachineIdentity("unreadable", "test", None)


def test_an_unreadable_machine_and_another_device_refuses_without_writing(world):
    world.device(NEW_UID)
    world.reading[0] = UNREADABLE
    before = digest(world.state)
    with pytest.raises(UserKey.Error) as refused:
        local_signing_identity(world.app)
    assert refused.value.code == "USER_KEY_QUARANTINED" and "try again" not in str(refused.value)
    assert digest(world.state) == before


@pytest.mark.parametrize("stale", ["empty", "set-up-again"])
def test_an_unreadable_machine_and_an_unknown_or_stale_account_tells_nothing(world, stale):
    if stale == "empty":
        world.reading[0] = UNREADABLE
        _break(world, "damaged")
        signer = compose(world.app)
    else:
        signer = compose(world.app)
        world.reading[0] = UNREADABLE
        signer.store.fingerprint, signer.store.identity_status = None, "unreadable"
        fresh = _set_up_again(world)
    before = digest(world.state)
    with pytest.raises(UserKey.Error) as refused:
        signer.store.load_for_signing()
    assert refused.value.code == "USER_KEY_UNBOUND" and "try again" in str(refused.value)
    assert digest(world.state) == before
    if stale == "set-up-again":
        assert digest(world.state) == fresh


@pytest.mark.parametrize("account", ["empty", "set-up-again", "current"])
def test_an_unreadable_machine_keeps_a_quarantined_key_unchanged(world, account):
    signer = compose(world.app)
    if account == "set-up-again":
        _set_up_again(world)
    change_signing(world.state, signing_view(world.state)["key_id"], state="quarantined")
    world.reading[0] = UNREADABLE
    if account == "set-up-again":
        signer.store.fingerprint, signer.store.identity_status = None, "unreadable"
    else:
        world.app._user_key_signer = None
        if account == "empty":
            _break(world, "missing")
        signer = compose(world.app)
    before = digest(world.state)
    with pytest.raises(UserKey.Error) as refused:
        signer.store.load_for_signing()
    if account == "empty":
        assert refused.value.code == "USER_KEY_UNBOUND" and "try again" in str(refused.value)
    else:
        assert refused.value.code == "USER_KEY_QUARANTINED" and "try again" not in str(refused.value)
    assert digest(world.state) == before
    if account == "set-up-again":
        assert world.app._user_key_signer is None


def test_a_known_other_machine_is_quarantined_once_the_account_is_known(world):
    change_signing(world.state, signing_view(world.state)["key_id"], machine_fingerprint="another-machine")
    before = _files(world)
    _break(world, "damaged")
    _refused(world)
    _commit(signer_for(world.app))
    assert _files(world) == before
    _repair(world)
    with pytest.raises(UserKey.Error) as refused:
        local_signing_identity(world.app)
    assert refused.value.code == "USER_KEY_QUARANTINED"
    assert signing_view(world.state)["state"] == "quarantined"


def test_a_stale_signer_only_updates_a_fallback_fingerprint_and_leaves_the_new_key_usable(world):
    signer = compose(world.app)
    unchanged = _set_up_again(world)
    fresh = signing_view(world.state)
    change_signing(world.state, fresh["key_id"], machine_fingerprint=machine_fallback_fingerprint())
    with pytest.raises(UserKey.Error) as refused:
        signer.store.load_for_signing()
    assert refused.value.code == "USER_KEY_UNBOUND"
    after = signing_view(world.state)
    assert {k for k in after if after[k] != fresh[k]} == set()
    assert after["state"] == "unbound" and after["device_uid"] == NEW_UID
    assert digest(world.state) == unchanged
    assert _status(world)["state"] == "unbound"
