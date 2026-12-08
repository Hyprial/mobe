"""Explicit owner confirmation pins one signed User Cell origin across restarts."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import json
from dataclasses import replace
from threading import Barrier

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.domain.cells.kinds.user.interface import (
    DeviceEvent, DevicePairing, DevicePairingPins, HandoffJournal, ReceivingDevice, delivery_digest,
)
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows


OWNER = CellIdentity("user:u.ou_" + "a" * 32, "https://issuer.test", "user:alice", True)
PHONE = "d." + "1" * 32
LAPTOP = "d." + "2" * 32


def proposal():
    keys = crypto.generate()
    events = (
        DeviceEvent.sign(OWNER, PHONE, 1, "active", *keys),
        DeviceEvent.sign(OWNER, LAPTOP, 1, "active", *crypto.generate()),
    )
    return DevicePairing.propose(OWNER, PHONE, keys, events), keys, events


def pins(path, identity=OWNER):
    return DevicePairingPins(SqliteDeliveryRows(path, DevicePairingPins.tables), identity)


def test_proposal_is_stable_and_requires_explicit_owner_confirmation(tmp_path):
    pairing, keys, events = proposal()
    assert pairing == DevicePairing.propose(OWNER, PHONE, keys, reversed(events))
    assert pairing.fingerprint == delivery_digest(pairing.wire())
    store = pins(tmp_path / "home")
    assert store.current() is None
    for device, local_keys, digest in [
        (LAPTOP, keys, pairing.fingerprint),
        (PHONE, crypto.generate(), pairing.fingerprint),
        (PHONE, keys, None),
        (PHONE, keys, "0" * 64),
    ]:
        with pytest.raises(CellError):
            store.confirm(pairing.wire(), digest, local_device=device, keys=local_keys)
        assert store.current() is None
    confirmed = store.confirm(pairing.wire(), pairing.fingerprint, local_device=PHONE, keys=keys)
    assert confirmed.confirmation and confirmed.fingerprint == pairing.fingerprint
    assert confirmed == store.confirm(pairing.wire(), pairing.fingerprint, local_device=PHONE, keys=keys)
    assert pins(tmp_path / "home", replace(OWNER, writer="user:renamed")).current() == confirmed

    other = pins(tmp_path / "second")
    with pytest.raises(CellError):
        other.join(confirmed.wire(), None)
    assert other.current() is None
    assert other.join(confirmed.wire(), pairing.fingerprint) == confirmed
    assert pins(tmp_path / "second").current() == confirmed


@pytest.mark.parametrize("identity", [
    replace(OWNER, authority="user:u.ou_" + "c" * 32),
    replace(OWNER, issuer="https://different.test"),
    replace(OWNER, home_bound=False),
])
def test_pairing_is_bound_to_the_committed_issuer_and_subject(tmp_path, identity):
    pairing, keys, _ = proposal()
    confirmed = pins(tmp_path / "first").confirm(pairing.wire(), pairing.fingerprint, local_device=PHONE, keys=keys)
    with pytest.raises(CellError):
        pins(tmp_path / "wrong", identity).join(confirmed.wire(), pairing.fingerprint)
    assert pins(tmp_path / "wrong").current() is None
    path = tmp_path / "pinned"
    pins(path).join(confirmed.wire(), pairing.fingerprint)
    with pytest.raises(CellError):
        pins(path, identity).current()


@pytest.mark.parametrize("change", ["key", "device", "roster", "purpose", "foreign-proof", "order", "duplicate"])
def test_self_consistent_fingerprint_cannot_replace_an_invalid_origin_proof(tmp_path, change):
    pairing, _, _ = proposal()
    other, _, _ = proposal()
    wire = pairing.wire()
    if change == "key":
        wire["proof"]["keyId"] = other.wire()["proof"]["keyId"]
    elif change == "device":
        wire["initialDevice"] = LAPTOP
    elif change == "roster":
        wire["roster"] = wire["roster"][:1]
    elif change == "purpose":
        wire["purpose"] = "mobe-user-device-membership-v1"
    elif change == "foreign-proof":
        wire["proof"] = other.wire()["proof"]
    elif change == "order":
        wire["roster"].reverse()
    else:
        wire["roster"].append(wire["roster"][0])
    store = pins(tmp_path / "pin")
    with pytest.raises(CellError) as error:
        DevicePairing.read(OWNER, wire, delivery_digest(wire))
    assert error.value.code in {"pairing-invalid", "pairing-proof-invalid"}
    assert store.current() is None


def test_distinct_parallel_confirmations_cannot_replace_the_winner(tmp_path):
    path = tmp_path / "pin"
    proposals = [proposal(), proposal()]
    barrier = Barrier(2)

    def claim(candidate):
        pairing, keys, _ = candidate
        store = pins(path)
        barrier.wait(timeout=5)
        try:
            return store.confirm(pairing.wire(), pairing.fingerprint, local_device=PHONE, keys=keys)
        except CellError as conflict:
            assert conflict.code == "pairing-conflict"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, proposals))
    winner, = (result for result in results if result is not None)
    loser, keys, _ = next(candidate for candidate in proposals if candidate[0].fingerprint != winner.fingerprint)
    foreign = pins(tmp_path / "other").confirm(loser.wire(), loser.fingerprint, local_device=PHONE, keys=keys)
    restored = pins(path)
    assert restored.current() == winner
    assert restored.join(winner.wire(), winner.fingerprint) == winner
    with pytest.raises(CellError, match="pairing-conflict"):
        restored.join(foreign.wire(), foreign.fingerprint)
    assert restored.current() == winner


def test_join_refuses_an_unconfirmed_but_valid_proposal(tmp_path):
    pairing, _, _ = proposal()
    target = pins(tmp_path / "second-home")
    with pytest.raises(CellError, match="pairing-unconfirmed"):
        target.join(pairing.wire(), pairing.fingerprint)
    assert target.current() is None


def test_stale_confirmation_and_bad_local_private_key_do_not_admit(tmp_path):
    pairing, keys, events = proposal()
    other, other_keys, _ = proposal()
    store = pins(tmp_path / "first")
    with pytest.raises(CellError, match="pairing-proof-invalid"):
        store.confirm(pairing.wire(), pairing.fingerprint, local_device=PHONE, keys=(*keys[:2], other_keys[2]))
    assert store.current() is None
    confirmed = store.confirm(pairing.wire(), pairing.fingerprint, local_device=PHONE, keys=keys)
    earlier_roster = DevicePairing.propose(OWNER, PHONE, keys, events[:1])
    earlier = pins(tmp_path / "old-home").confirm(
        earlier_roster.wire(), earlier_roster.fingerprint, local_device=PHONE, keys=keys,
    )
    for seal in (confirmed.wire()["proof"], other.wire()["proof"], earlier.wire()["confirmation"], None):
        wire = {**confirmed.wire(), "confirmation": seal}
        with pytest.raises(CellError, match="pairing-proof-invalid"):
            pins(tmp_path / "second").join(wire, pairing.fingerprint)
    assert pins(tmp_path / "second").current() is None

def test_pairing_wire_has_stable_fingerprint_and_confirmation(tmp_path):
    seed = bytes(range(32))
    public = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
    keys = (crypto.key_id(public), b64encode(public).decode(), b64encode(seed).decode())
    event = DeviceEvent.sign(OWNER, PHONE, 1, "active", *keys)
    candidate = DevicePairing.propose(OWNER, PHONE, keys, [event])
    assert candidate.fingerprint == "5ae9f8c408fcf6c737663171cc0a209264587bd2fd05fc3fa35837760bab7a1f"
    confirmed = pins(tmp_path / "owner").confirm(
        candidate.wire(), candidate.fingerprint, local_device=PHONE, keys=keys,
    )
    assert confirmed.confirmation == (
        "9Z1UnE82l76kiMLk2R9fv9paEC3TgwhwRhbLCP4p1neVeJ9qvN75LigTdciREptsu6uSjnntQLyZjz155yirCQ=="
    )


def test_reopening_a_damaged_confirmed_record_refuses_replacement(tmp_path):
    path = tmp_path / "owner"
    candidate, keys, _ = proposal()
    confirmed = pins(path).confirm(candidate.wire(), candidate.fingerprint, local_device=PHONE, keys=keys)
    store = SqliteDeliveryRows(path, DevicePairingPins.tables)
    with store.transaction() as rows:
        rows.put("owner_pairing", 1, candidate.fingerprint, json.dumps(candidate.wire()))
    restarted = pins(path)
    with pytest.raises(CellError, match="pairing-unconfirmed"):
        restarted.current()
    with pytest.raises(CellError, match="pairing-unconfirmed"):
        restarted.join(confirmed.wire(), confirmed.fingerprint)
    with store.transaction(write=False) as rows:
        assert json.loads(rows.get("owner_pairing", 1)[1]) == candidate.wire()


def test_old_receipts_and_selected_device_survive_pinning_and_restart(tmp_path):
    path = tmp_path / "already-installed"
    candidate, keys, _ = proposal()
    journal = HandoffJournal(SqliteDeliveryRows(path, HandoffJournal.tables), OWNER.authority, OWNER.issuer, PHONE)
    selection = ReceivingDevice(PHONE, 1, "adapter", "route").document()
    journal.install(selection, [], local_key_id=keys[0])
    receipt = {"effect": "already-posted"}
    journal.admit(selection, "op1", "digest", local_key_id=keys[0])
    journal.settle("op1", "digest", receipt)

    installed = pins(path)
    assert installed.current() is None
    installed.confirm(candidate.wire(), candidate.fingerprint, local_device=PHONE, keys=keys)

    restarted = HandoffJournal(SqliteDeliveryRows(path, HandoffJournal.tables), OWNER.authority, OWNER.issuer, PHONE)
    assert restarted.permits_local_copy(selection, keys[0])
    assert restarted.receipt("op1", "digest", original=selection) == receipt
    assert not restarted.admit(selection, "op1", "digest", local_key_id=keys[0])


def test_size_limit_also_applies_when_adding_the_confirmation(tmp_path):
    owner = replace(OWNER, issuer="https://issuer.test/" + "x" * 32286)
    keys = crypto.generate()
    event = DeviceEvent.sign(owner, PHONE, 1, "active", *keys)
    candidate = DevicePairing.propose(owner, PHONE, keys, [event])
    store = pins(tmp_path / "size", owner)
    with pytest.raises(CellError, match="pairing-invalid"):
        store.confirm(candidate.wire(), candidate.fingerprint, local_device=PHONE, keys=keys)
    assert store.current() is None
