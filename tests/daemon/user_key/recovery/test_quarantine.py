import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.core.domain.cells.kinds.user.impl.devices import DeviceEvent, DeviceRegistry
from mobe.core.domain.cells.kinds.user.impl.proofs import sign, verify
from mobe.core.domain.cells.ports import CellIdentity
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import MachineIdentity, ipc_errors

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


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)


def backups(keys):
    return keys.root / "quarantine" / "recovery"


def date_at(age=0):
    return (datetime.now(UTC).date() - timedelta(days=age)).strftime("%Y%m%d")


def seed(keys, record, *, age=0):
    directory = backups(keys)
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / (date_at(age) + "-" + record["keyId"].replace(":", "-") + ".json")
    write(path, {**record, "state": "quarantined"})
    return path


def disk(keys):
    return keys.root / "key.json"


def test_signing_quarantine_recovers_in_place_without_revocation_file(tmp_path, caplog):
    original = store(tmp_path)
    key = original.ensure()
    original.mark_bound(key["keyId"])
    private = read(disk(original))["privateKey"]
    assert store(tmp_path, B).status()["state"] == "quarantined"
    restored = store(tmp_path).ensure()
    assert restored == key
    assert read(disk(original))["privateKey"] == private
    assert private not in repr(restored) and private not in caplog.text
    assert A.fingerprint not in caplog.text and B.fingerprint not in caplog.text


def test_signing_switchback_and_backup_limit(tmp_path, monkeypatch):
    keys = store(tmp_path)
    original = keys.ensure()
    other = store(tmp_path, B).ensure()
    for _ in range(10):
        assert keys.ensure() == original
        saved, = backups(keys).glob("*.json")
        assert read(saved)["keyId"] == other["keyId"]
        assert store(tmp_path, B).ensure() == other
    for i in range(5):
        reading = MachineIdentity("known", "test", f"test-machine-{i}")
        with monkeypatch.context() as patch:
            instant = datetime.now(UTC) + timedelta(days=i)
            patch.setattr(signing, "datetime", type("Clock", (), {"now": staticmethod(lambda _: instant)}))
            store(tmp_path, reading).ensure()
            assert len(list(backups(keys).glob("*.json"))) <= 3
    assert len(list(backups(keys).glob("*.json"))) == 3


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
    before = disk(keys).read_bytes()
    if mismatch == "unreadable":
        with pytest.raises(signing.Error) as refused:
            candidate.ensure()
        assert refused.value.code == ipc_errors.USER_KEY_ABSENT
        assert disk(keys).read_bytes() == before
    else:
        assert candidate.ensure() != original
        saved, = backups(keys).glob("*.json")
        assert read(saved)["keyId"] == original["keyId"]
        assert store(tmp_path).ensure() == original


def test_absent_reading_preserves_a_current_key(tmp_path):
    keys = store(tmp_path)
    current = keys.ensure()
    before = disk(keys).read_bytes()
    assert store(tmp_path, ABSENT).ensure() == current
    assert disk(keys).read_bytes() == before
    assert not backups(keys).exists()


@pytest.mark.parametrize(("age", "restored"), [(30, True), (31, False), (-1, False)])
def test_backup_uses_utc_date_and_active_key_keeps_fresh_backup(tmp_path, age, restored):
    keys = store(tmp_path)
    original = keys.ensure()
    saved = seed(keys, read(disk(keys)), age=age)
    os.utime(saved, (1, 1))
    disk(keys).unlink()
    other = store(tmp_path, B)
    active = other.ensure()
    for _ in range(2):
        assert other.ensure() == active
        assert saved.exists() == restored
    assert (store(tmp_path).ensure() == original) == restored


@pytest.mark.parametrize("kind", ["owner", "name", "pair", "mode", "symlink", "hardlink", "date"])
def test_invalid_backup_is_never_restored(tmp_path, kind):
    keys = store(tmp_path)
    original = keys.ensure()
    value = read(disk(keys))
    saved = seed(keys, value)
    alternate = tmp_path / "protected-fixture"
    if kind == "owner":
        write(saved, {**read(saved), "owner": "different@test.invalid"})
    elif kind == "name":
        saved = saved.rename(saved.with_name(f"{date_at()}-ed25519-{'0' * 32}.json"))
    elif kind == "pair":
        write(saved, {**read(saved), "privateKey": signing.generate()[2]})
    elif kind == "mode":
        saved.chmod(0o644)
    elif kind in {"symlink", "hardlink"}:
        saved.rename(alternate)
        (saved.symlink_to if kind == "symlink" else saved.hardlink_to)(alternate)
    else:
        saved = saved.rename(saved.with_name("99999999" + saved.name[8:]))
    disk(keys).unlink()
    assert store(tmp_path).ensure() != original
    assert not saved.exists() and not saved.is_symlink()
    if kind in {"symlink", "hardlink"}:
        assert read(alternate)["privateKey"] == value["privateKey"]


def test_cleanup_unlink_failure_is_retried(tmp_path, monkeypatch, caplog):
    keys = store(tmp_path)
    original = keys.ensure()
    saved = seed(keys, read(disk(keys)))
    private = read(disk(keys))["privateKey"]
    assert not PureWindowsPath(saved.name).drive and ":" not in saved.name
    unlink = Path.unlink

    def fail_once(path, *args, **kwargs):
        if path == saved:
            raise PermissionError("injected detail")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_once)
        assert keys.ensure() == original
        assert saved.exists()
        assert caplog.text
        assert private not in caplog.text and saved.name not in caplog.text
        assert "injected detail" not in caplog.text
    assert store(tmp_path).ensure() == original
    assert not saved.exists()


@pytest.mark.parametrize("phase", ["before-backup", "after-backup", "scrubbed", "archived", "retired", "new", "restored"])
def test_reopens_after_each_interrupted_replacement(tmp_path, monkeypatch, phase):
    keys = store(tmp_path)
    original = keys.ensure()
    old_private = read(disk(keys))["privateKey"]
    store(tmp_path, B).status()
    revoked = frozenset({original["keyId"]}) if phase == "retired" else frozenset()
    write_record = signing._write_key_record
    restored_backup = seed(keys, read(disk(keys))) if phase == "restored" else None
    if restored_backup is not None:
        write(disk(keys), {k: v for k, v in read(disk(keys)).items() if k != "privateKey"})

    def interrupt(path, document):
        is_backup = path.parent.name == "recovery"
        is_current = path == disk(keys)
        if phase == "before-backup" and is_backup:
            raise OSError("injected")
        write_record(path, document)
        matches = {
            "after-backup": is_backup,
            "scrubbed": is_current and document["state"] == "quarantined" and "privateKey" not in document,
            "archived": path.parent.name == "quarantine",
            "retired": is_current and document["state"] == "retired" and "privateKey" not in document,
            "new": is_current and document["state"] == "unbound" and document["keyId"] != original["keyId"],
            "restored": is_current and document["state"] == "unbound" and document["keyId"] == original["keyId"],
        }
        if matches.get(phase):
            raise OSError("injected")

    reading = A if phase == "restored" else B
    with monkeypatch.context() as patch:
        patch.setattr(signing, "_write_key_record", interrupt)
        with pytest.raises(signing.Error) as refused:
            store(tmp_path, reading).ensure(revoked_key_ids=revoked)
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
    saved = list(backups(keys).glob("*.json"))
    if phase in {"before-backup", "after-backup"}:
        assert read(disk(keys))["privateKey"] == old_private
    if phase in {"scrubbed", "archived", "retired"}:
        assert "privateKey" not in read(disk(keys))
    assert bool(saved) == (phase not in {"before-backup", "retired"})
    if phase in {"new", "retired"}:
        answer = store(tmp_path, B).ensure(revoked_key_ids=revoked)
        assert answer != original
        if phase == "new":
            assert store(tmp_path).ensure() == original
        else:
            assert not list(backups(keys).glob("*.json"))
    else:
        assert store(tmp_path).ensure() == original
        assert not list(backups(keys).glob("*.json"))


def test_retry_reuses_backup_name_without_refreshing_date(tmp_path, monkeypatch):
    keys = store(tmp_path)
    keys.ensure()
    store(tmp_path, B).status()
    saved = seed(keys, read(disk(keys)), age=4)
    store(tmp_path, B).ensure()
    assert list(backups(keys).glob("*.json")) == [saved]


@pytest.mark.parametrize("age", [31, -1])
def test_retry_replaces_stale_same_id_backup(tmp_path, age):
    keys = store(tmp_path)
    original = keys.ensure()
    store(tmp_path, B).status()
    saved = seed(keys, read(disk(keys)), age=age)

    store(tmp_path, B).ensure()

    replacement, = backups(keys).iterdir()
    assert not saved.exists()
    assert replacement.name == date_at() + saved.name[8:]
    assert store(tmp_path).ensure() == original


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

    assert {read(path)["keyId"] for path in backups(keys[0]).iterdir()} == {ids[0], ids[2], ids[3]}
    assert store(tmp_path, readings[0]).ensure()["keyId"] == ids[0]


@pytest.mark.parametrize("read_fails", [False, True], ids=["control", "io-error"])
def test_usable_current_preserves_backup_during_temporary_read_failure(tmp_path, monkeypatch, read_fails):
    keys = store(tmp_path)
    original = keys.ensure()
    other = store(tmp_path, B)
    active = other.ensure()
    saved, = backups(keys).iterdir()
    before = saved.read_bytes()
    read_file = signing.read_private_file

    def read_with_fault(path, **kwargs):
        if read_fails and path == saved:
            raise OSError("injected read failure")
        return read_file(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(signing, "read_private_file", read_with_fault)
        assert other.ensure() == active
        assert saved.is_file() and saved.read_bytes() == before
    assert store(tmp_path).ensure() == original


def test_incomplete_scan_preserves_current_before_replacement(tmp_path, monkeypatch):
    keys = store(tmp_path)
    original = keys.ensure()
    current = disk(keys)
    saved = seed(keys, read(current))
    before = current.read_bytes(), saved.read_bytes()
    read_file = signing.read_private_file

    def read_with_fault(path, **kwargs):
        if path == saved:
            raise OSError("injected read failure")
        return read_file(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(signing, "read_private_file", read_with_fault)
        with pytest.raises(signing.Error) as refused:
            store(tmp_path, B).ensure()
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
        assert (current.read_bytes(), saved.read_bytes()) == before
    assert store(tmp_path).ensure() == original


def test_offline_mismatch_keeps_the_only_private_copy_for_later_recovery(tmp_path):
    keys = store(tmp_path)
    original = keys.ensure()
    store(tmp_path, B).status()
    current = read(disk(keys))
    saved = seed(keys, current)
    current.pop("privateKey")
    write(disk(keys), current)
    before = disk(keys).read_bytes(), saved.read_bytes()

    for _ in range(2):
        with pytest.raises(signing.Error) as refused:
            store(tmp_path, B).ensure(existing_only=True)
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
        assert saved.exists() and (disk(keys).read_bytes(), saved.read_bytes()) == before
    assert store(tmp_path).ensure(existing_only=True) == original


def test_incomplete_scan_skips_count_eviction(tmp_path, monkeypatch):
    keys = store(tmp_path)
    active = keys.ensure()
    saved = []
    for index in range(5):
        fixture = store(tmp_path / f"fixture-{index}")
        fixture.ensure()
        saved.append(seed(keys, read(disk(fixture)), age=index))
    before = {path: path.read_bytes() for path in saved}
    read_file = signing.read_private_file

    def read_with_fault(path, **kwargs):
        if path == saved[0]:
            raise OSError("injected read failure")
        return read_file(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(signing, "read_private_file", read_with_fault)
        assert keys.ensure() == active
        assert set(backups(keys).iterdir()) == set(saved)
        assert {path: path.read_bytes() for path in saved} == before
    assert keys.ensure() == active
    assert set(backups(keys).iterdir()) == set(saved[:3])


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
    assert not list(backups(keys).glob("*.json"))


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
