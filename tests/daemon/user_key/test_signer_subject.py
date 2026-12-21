"""A signer that does not know its account may refuse, but never condemn the key."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_delivery.owner import local_signing_identity
from mobe.core.app.user_key.ipc import compose, handle, signer_for
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.identity import DeviceRecord, UserKey, machine_fingerprint, read_device_record, write_device_record
from mobe.kernel import atomic_json_write

OWNER = "alice@test.invalid"
UID = "12345678123442348234123456789abc"
SETTINGS = {"owner": OWNER, "identityMode": "oidc", "identityIssuer": "https://issuer.example.test", "userId": "test-sub"}


@pytest.fixture
def world(tmp_path):
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir(mode=0o700)
    atomic_json_write(home / "settings.json", SETTINGS)

    def device(uid):
        write_device_record(home, DeviceRecord(
            "test-node", OWNER, "nodekey:server", "nodekey:client", device_uid=uid, name=uid and "synthetic-device",
        ))

    device(UID)
    store = UserKey.Store(state_dir=state, owner=OWNER, subject="test-sub", device_uid=UID,
                          fingerprint=machine_fingerprint())
    store.ensure()
    app = SimpleNamespace(mobe_home=home, state_dir=state, owner=OWNER, user_id="test-sub", node_id="test-node")
    return SimpleNamespace(app=app, home=home, state=state, store=store, key=store.root / "key.json", device=device,
                           settings=home / "settings.json")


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


def _refused(world):
    with pytest.raises(UserKey.Error) as refused:
        local_signing_identity(world.app)
    assert refused.value.code == "USER_KEY_UNBOUND"
    assert "try again" in str(refused.value)


@pytest.mark.parametrize("how", ["missing", "damaged", "no-device-uid"])
def test_a_start_without_a_readable_account_recovers_without_a_restart(world, how):
    before = world.key.read_bytes()
    _break(world, how)
    compose(world.app)
    _refused(world)
    assert world.key.read_bytes() == before
    _repair(world)
    device, (_, public, _) = local_signing_identity(world.app)
    assert device == "d." + UID and public == json.loads(before)["publicKey"]
    assert signer_for(world.app) is signer_for(world.app)
    assert world.key.read_bytes() == before


def test_a_permanently_unreadable_account_keeps_refusing_and_changes_nothing(world):
    before = world.key.read_bytes()
    _break(world, "damaged")
    for _ in range(5):
        _refused(world)
        assert handle("userKey.status", world.app, {}, trusted_message_origin="ipc")["state"] == "unavailable"
    assert world.key.read_bytes() == before
    assert not (world.store.root / "quarantine").exists()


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
    assert json.loads(world.key.read_text())["state"] == "quarantined"


@pytest.mark.parametrize("field", ["subject", "device_uid", "fingerprint"])
@pytest.mark.parametrize("operation", ["status", "load_for_signing", "mark_bound", "mark_revoked", "ensure"])
def test_no_store_operation_writes_without_a_complete_identity(world, field, operation):
    before = world.key.read_bytes()
    setattr(world.store, field, "")
    arguments = (json.loads(before)["keyId"],) if operation.startswith("mark") else ()
    with pytest.raises(UserKey.Error) as refused:
        getattr(world.store, operation)(*arguments)
    assert refused.value.code != "USER_KEY_QUARANTINED"
    assert world.key.read_bytes() == before


def test_a_new_login_replaces_a_key_that_was_already_quarantined(world):
    old = json.loads(world.key.read_text())
    atomic_json_write(world.key, {**old, "state": "quarantined"})
    world.key.chmod(0o600)
    ensure_login_user_key(world.home, world.state, OWNER, read_device_record(world.home))
    _, (_, public, _) = local_signing_identity(world.app)
    assert public != old["publicKey"]
