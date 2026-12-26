import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.core.domain.cells.kinds.user.user_key.storage.signing import SigningRows
from mobe.core.domain.cells.kinds.user.impl.devices import DeviceEvent, DeviceRegistry
from mobe.core.domain.cells.kinds.user.impl.proofs import sign, verify
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import MachineIdentity, ipc_errors
from tests.support.user_keys import change_signing, current_signing, day, saved_signing, signing_rows, snapshot

OWNER = "owner@test.invalid"
SUBJECT = "test-sub"
DEVICE = "a" * 32
A = MachineIdentity("known", "test", "machine-a")
B = MachineIdentity("known", "test", "machine-b")
ABSENT = MachineIdentity("absent", "fallback", "machine-fallback")
UNREADABLE = MachineIdentity("unreadable", "unknown", None)


def store(root, reading=A, *, subject=SUBJECT, device=DEVICE):
    return signing.Store(state_dir=root, owner=OWNER, subject=subject,
                         device_uid=device, identity=reading)


def saved_ids(root):
    return {row["key_id"] for row in saved_signing(root)}


def test_signing_quarantine_recovers_in_place_without_revocation_file(tmp_path, caplog):
    original = store(tmp_path)
    key = original.ensure()
    original.mark_bound(key["keyId"])
    private = current_signing(tmp_path)["private_key"]
    assert store(tmp_path, B).status()["state"] == "quarantined"
    restored = store(tmp_path).ensure()
    assert restored == key
    unchanged = current_signing(tmp_path)["private_key"] == private
    assert unchanged
    assert private not in repr(restored) and private not in caplog.text
    assert A.fingerprint not in caplog.text and B.fingerprint not in caplog.text


def test_signing_switchback_and_backup_limit(tmp_path, monkeypatch):
    keys = store(tmp_path)
    original = keys.ensure()
    other = store(tmp_path, B).ensure()
    for _ in range(10):
        assert keys.ensure() == original
        assert saved_ids(tmp_path) == {other["keyId"]}
        assert store(tmp_path, B).ensure() == other
    for i in range(5):
        reading = MachineIdentity("known", "test", f"test-machine-{i}")
        with monkeypatch.context() as patch:
            instant = datetime.now(UTC) + timedelta(days=i)
            patch.setattr(signing, "datetime", type("Clock", (), {"now": staticmethod(lambda _: instant)}))
            store(tmp_path, reading).ensure()
            assert len(saved_ids(tmp_path)) <= 3
    assert len(saved_ids(tmp_path)) == 3
    as_expected = bool(len(signing_rows(tmp_path)) == 7)
    assert as_expected


@pytest.mark.parametrize("mismatch", ["machine", "device", "subject", "absent", "unreadable"])
def test_quarantine_identity_mismatch_does_not_restore(tmp_path, mismatch):
    keys = store(tmp_path)
    original = keys.ensure()
    store(tmp_path, B).status()
    candidate = {
        "machine": store(tmp_path, B), "device": store(tmp_path, device="b" * 32),
        "subject": store(tmp_path, subject="different-sub"), "absent": store(tmp_path, ABSENT),
        "unreadable": store(tmp_path, UNREADABLE),
    }[mismatch]
    before = snapshot(tmp_path)
    if mismatch == "unreadable":
        with pytest.raises(signing.Error) as refused:
            candidate.ensure()
        assert refused.value.code == ipc_errors.USER_KEY_ABSENT
        assert snapshot(tmp_path) == before
    else:
        assert candidate.ensure() != original
        assert saved_ids(tmp_path) == {original["keyId"]}
        assert store(tmp_path).ensure() == original


def test_absent_reading_preserves_a_current_key(tmp_path):
    keys = store(tmp_path)
    current = keys.ensure()
    before = snapshot(tmp_path)
    assert store(tmp_path, ABSENT).ensure() == current
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(("age", "restored"), [(30, True), (31, False), (-1, False)])
def test_a_saved_key_uses_its_utc_date_and_a_usable_key_keeps_a_fresh_one(tmp_path, age, restored):
    original = store(tmp_path).ensure()
    other = store(tmp_path, B)
    active = other.ensure()
    change_signing(tmp_path, original["keyId"], set_aside_on=day(age).isoformat())
    for _ in range(2):
        assert other.ensure() == active
        assert saved_ids(tmp_path) == ({original["keyId"]} if restored else set())
    assert (store(tmp_path).ensure() == original) == restored


STEPS = ["prune", "update", "set_aside", "install"]


@pytest.mark.parametrize("direction", ["replace", "switch-back"])
@pytest.mark.parametrize("step", STEPS)
def test_a_switch_that_stops_after_any_step_changes_nothing(tmp_path, step, direction):
    """The process ends inside the transaction, as in a power cut; the next start finds the old state."""
    original = store(tmp_path).ensure()
    target = B
    if direction == "switch-back":
        replaced = store(tmp_path, B).ensure()
        target = A
    before = snapshot(tmp_path)
    script = """
import os, sys
from pathlib import Path
from mobe.core.domain.cells.kinds.user.user_key.storage.signing import SigningRows
from mobe.identity import UserKey
from mobe.kernel import MachineIdentity
step = getattr(SigningRows, sys.argv[6])
def stop(self, *args, **kwargs):
    step(self, *args, **kwargs)
    os._exit(9)
setattr(SigningRows, sys.argv[6], stop)
UserKey.Store(state_dir=Path(sys.argv[1]), owner=sys.argv[2], subject=sys.argv[3], device_uid=sys.argv[4],
              identity=MachineIdentity("known", "test", sys.argv[5])).ensure()
"""
    ended = subprocess.run(
        [sys.executable, "-I", "-c", script, str(tmp_path), OWNER, SUBJECT, DEVICE, target.fingerprint, step],
        timeout=30)
    assert ended.returncode == 9
    assert snapshot(tmp_path) == before
    if direction == "switch-back":
        assert store(tmp_path, B).ensure() == replaced
    assert store(tmp_path).ensure() == original


def test_a_failed_write_reports_the_error_and_changes_nothing(tmp_path, monkeypatch):
    original = store(tmp_path).ensure()
    before = snapshot(tmp_path)

    def fail(*_args):
        raise sqlite3.OperationalError("injected detail")

    with monkeypatch.context() as patch:
        patch.setattr(SigningRows, "install", fail)
        with pytest.raises(signing.Error) as refused:
            store(tmp_path, B).ensure()
    assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED and "injected" not in str(refused.value)
    assert snapshot(tmp_path) == before
    assert store(tmp_path).ensure() == original


def test_a_revoked_key_is_replaced_and_never_saved(tmp_path):
    original = store(tmp_path).ensure()
    store(tmp_path, B).status()
    revoked = frozenset({original["keyId"]})
    answer = store(tmp_path, B).ensure(revoked_key_ids=revoked)
    assert answer["keyId"] != original["keyId"]
    assert saved_ids(tmp_path) == set()
    assert store(tmp_path).ensure()["keyId"] != original["keyId"]


@pytest.mark.parametrize("same_day", [False, True], ids=["across-days", "same-day"])
def test_switchback_retains_the_new_backup_and_exact_survivors(tmp_path, monkeypatch, same_day):
    first = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    instant = first
    monkeypatch.setattr(signing, "datetime", type("Clock", (), {"now": staticmethod(lambda _: instant)}))
    readings = [MachineIdentity("known", "test", f"machine-{index}") for index in range(5)]
    keys = [store(tmp_path, reading) for reading in readings]
    ids = []
    for index, key in enumerate(keys[:4]):
        instant = first + timedelta(days=0 if same_day else index, seconds=index)
        ids.append(key.ensure()["keyId"])
    assert keys[0].ensure()["keyId"] == ids[0]
    instant += timedelta(seconds=1)
    keys[4].ensure()

    assert saved_ids(tmp_path) == {ids[0], ids[2], ids[3]}
    assert store(tmp_path, readings[0]).ensure()["keyId"] == ids[0]


def test_an_offline_start_on_another_machine_keeps_the_key_for_later_recovery(tmp_path):
    original = store(tmp_path).ensure()
    for _ in range(2):
        with pytest.raises(signing.Error) as refused:
            store(tmp_path, B).ensure(existing_only=True)
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
        kept = current_signing(tmp_path)["private_key"] is not None
        assert kept
    assert store(tmp_path).ensure(existing_only=True) == original


def test_two_processes_ensure_one_key(tmp_path):
    keys = store(tmp_path)
    original = keys.ensure()
    store(tmp_path, B).status()
    script = """
import sys
from pathlib import Path
from mobe.identity import UserKey
from mobe.kernel import MachineIdentity
keys = UserKey.Store(state_dir=Path(sys.argv[1]), owner=sys.argv[2], subject=sys.argv[3],
                     device_uid=sys.argv[4], identity=MachineIdentity('known', 'test', 'machine-a'))
if not sys.stdin.readline():
    sys.exit(4)
print(keys.ensure()['keyId'])
"""
    args = [sys.executable, "-I", "-c", script, str(tmp_path), OWNER, SUBJECT, DEVICE]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as one:
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as two:
            for process in (one, two):
                process.stdin.write("start\n")
                process.stdin.flush()
            results = [process.communicate(timeout=15)[0].strip() for process in (one, two)]
    assert one.returncode == two.returncode == 0
    assert results == [original["keyId"]] * 2
    assert store(tmp_path).ensure() == original
    assert saved_ids(tmp_path) == set()


@pytest.mark.parametrize("replacement_approved", [False, True])
def test_restored_key_obeys_the_device_approval_generation(tmp_path, replacement_approved):
    cell = CellIdentity("user:u.12345678-1234-4321-8123-123456789abc", "https://issuer.test.invalid",
                        "user:owner", home_bound=True)
    device = "d." + DEVICE
    header = {"purpose": "mobe-user-delivery-paired-handoff-v1"}

    def credentials(keys):
        local = keys.load_for_signing()
        return local.key_id, local.public_key, local.private_key

    keys = store(tmp_path)
    keys.ensure()
    events = [DeviceEvent.sign(cell, device, 1, "active", *credentials(keys))]
    replacement = store(tmp_path, B)
    replacement.ensure()
    if replacement_approved:
        events.append(DeviceEvent.sign(cell, device, 2, "active", *credentials(replacement)))
    keys.ensure()
    restored = credentials(keys)
    registry = DeviceRegistry(cell, events)
    if replacement_approved:
        with pytest.raises(HandoffError, match="device signing key is not registered"):
            sign(registry, device, restored, header)
        events.append(DeviceEvent.sign(cell, device, 3, "active", *restored))
        registry = DeviceRegistry(cell, events)
    verify(registry, device, sign(registry, device, restored, header), header)
