"""Explicit first pairing gates external delivery without changing a home's login or inbox."""

import pytest

from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import DeviceRecord, IdentityTransactionLock, read_identity_snapshot, write_device_record
from mobe.kernel import DaemonRequestError
from tests.daemon.cells.user.devices.test_device_operator import Application, local_state, owner_app as owner_app
from tests.daemon.cells.user.devices.test_owner_records import storage_peers as storage_peers
from tests.daemon.cells.user.test_login_recovery import commit


def register_device(owner_app):
    device = "d.11111111111141118111111111111111"
    write_device_record(owner_app.mobe_home, DeviceRecord(
        "test", owner_app.owner, "nodekey:testserver", "nodekey:testclient", device_uid=device[2:], name="test",
    ))
    key = signer_for(owner_app).store.ensure()
    nomination = {"device": device, "keyId": key["keyId"], "loginGeneration": 1}
    owner_app.handle("user.device.registerLocal", {**nomination, "generation": 1, "state": "active"},
                     _trusted_message_origin="ipc")
    return nomination


@pytest.fixture
def nominated(owner_app):
    return register_device(owner_app)


def pairing(app, action, params):
    return app.handle(f"user.device.pairing.{action}", params, _trusted_message_origin="ipc")


def test_local_self_registration_does_not_activate_unpaired_home(owner_app, nominated):
    assert local_state(owner_app, nominated["device"])["state"] == "active"
    assert not (owner_app.state_dir / "user-device-pairing.sqlite3").exists()
    with pytest.raises(HandoffError):
        verified_local_registry(owner_app, 1)


def test_confirmation_pins_the_authenticated_proposal_and_survives_reopen(owner_app, nominated):
    proposal = pairing(owner_app, "propose", nominated)
    assert not (owner_app.state_dir / "user-device-pairing.sqlite3").exists()
    with pytest.raises(HandoffError):
        verified_local_registry(owner_app, 1)
    with pytest.raises(DaemonRequestError):
        pairing(owner_app, "join", {**proposal, "loginGeneration": 1})
    with pytest.raises(DaemonRequestError):
        pairing(owner_app, "confirm", {**proposal, "fingerprint": "0" * 64, "loginGeneration": 1})
    with pytest.raises(DaemonRequestError):
        pairing(owner_app, "confirm", {**proposal, "loginGeneration": 2})
    confirmed = pairing(owner_app, "confirm", {**proposal, "loginGeneration": 1})
    assert confirmed["fingerprint"] == proposal["fingerprint"]
    assert confirmed["record"] != proposal["record"]
    restarted = Application(owner_app.mobe_home, owner_app.fs)
    assert pairing(restarted, "confirm", {**proposal, "loginGeneration": 1}) == confirmed
    assert local_state(restarted, nominated["device"])["state"] == "active"
    assert verified_local_registry(restarted, 1).state(nominated["device"]) == "active"

def test_joined_home_requires_confirmed_pairing_and_replicated_owner_history(owner_app, tmp_path, storage_peers):
    first = storage_peers.add("node-a", "user:alice")
    second = storage_peers.add("node-b", "user:alice")
    owner_app.fs = first.fs
    nominated = register_device(owner_app)
    proposed = pairing(owner_app, "propose", nominated)
    home = tmp_path / "joining"
    commit(home)
    joining = Application(home, second.fs)
    with IdentityTransactionLock.acquire(home):
        ensure_login_cell(home, joining.state_dir, read_identity_snapshot(home))
    with pytest.raises(DaemonRequestError):
        pairing(joining, "join", {**proposed, "loginGeneration": 1})
    confirmed = pairing(owner_app, "confirm", {**proposed, "loginGeneration": 1})
    assert pairing(joining, "join", {**confirmed, "loginGeneration": 1}) == confirmed
    with pytest.raises(DaemonRequestError):
        local_state(joining, nominated["device"])
    with pytest.raises(HandoffError):
        verified_local_registry(joining, 1)
    space, = first.fs.spaces()
    first.sync(space.space_id)
    second.fs.join(space.space_id)
    for _ in range(3):
        storage_peers.pull_all(space.space_id)
    reopened = Application(home, second.fs)
    assert local_state(reopened, nominated["device"])["state"] == "active"
    assert verified_local_registry(reopened, 1).state(nominated["device"]) == "active"
    revoked = owner_app.handle("user.device.registerLocal", {
        **nominated, "generation": 1, "state": "revoked",
    }, _trusted_message_origin="ipc")
    for _ in range(3):
        storage_peers.pull_all(space.space_id)
    with pytest.raises(DaemonRequestError):
        local_state(reopened, nominated["device"])
    with pytest.raises(HandoffError):
        verified_local_registry(reopened, 1)
    reopened.handle("user.device.approve", {
        "event": revoked["event"], "loginGeneration": 1,
    }, _trusted_message_origin="ipc")
    assert local_state(reopened, nominated["device"])["state"] == "revoked"
    assert verified_local_registry(reopened, 1).state(nominated["device"]) == "revoked"
