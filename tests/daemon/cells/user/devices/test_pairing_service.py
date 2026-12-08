"""Explicit first pairing gates external delivery without changing a home's login or inbox."""

import pytest

from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import DeviceRecord, write_device_record
from mobe.kernel import DaemonRequestError
from tests.daemon.cells.user.devices.test_device_operator import Application, local_state, owner_app as owner_app


@pytest.fixture
def nominated(owner_app):
    device = "d.11111111111141118111111111111111"
    write_device_record(owner_app.mobe_home, DeviceRecord(
        "test", owner_app.owner, "nodekey:testserver", "nodekey:testclient", device_uid=device[2:], name="test",
    ))
    key = signer_for(owner_app).store.ensure()
    nomination = {"device": device, "keyId": key["keyId"], "loginGeneration": 1}
    owner_app.handle("user.device.registerLocal", {**nomination, "generation": 1, "state": "active"},
                     _trusted_message_origin="ipc")
    return nomination


def test_local_self_registration_does_not_activate_unpaired_home(owner_app, nominated):
    assert local_state(owner_app, nominated["device"])["state"] == "active"
    with pytest.raises(HandoffError):
        verified_local_registry(owner_app, 1)


def test_confirmation_pins_the_authenticated_proposal_and_survives_reopen(owner_app, nominated):
    proposal = owner_app._owner_pairing("propose", nominated)
    with pytest.raises(HandoffError):
        verified_local_registry(owner_app, 1)
    with pytest.raises(DaemonRequestError):
        owner_app._owner_pairing("join", {**proposal, "loginGeneration": 1})
    with pytest.raises(DaemonRequestError):
        owner_app._owner_pairing("confirm", {**proposal, "fingerprint": "0" * 64, "loginGeneration": 1})
    with pytest.raises(DaemonRequestError):
        owner_app._owner_pairing("confirm", {**proposal, "loginGeneration": 2})
    confirmed = owner_app._owner_pairing("confirm", {**proposal, "loginGeneration": 1})
    assert confirmed["fingerprint"] == proposal["fingerprint"]
    assert confirmed["record"] != proposal["record"]
    restarted = Application(owner_app.mobe_home, owner_app.fs)
    assert restarted._owner_pairing("confirm", {**proposal, "loginGeneration": 1}) == confirmed
    assert verified_local_registry(restarted, 1).state(nominated["device"]) == "active"
