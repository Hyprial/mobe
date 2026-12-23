import errno
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from mobe.core.app.application import startup as daemon_startup
from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.account_lifecycle import ServingOnboardingGateway
from mobe.core.app.application.onboarding.lifecycle import recovery as startup
from mobe.core.app.onboarding.operations import OperationService
from mobe.core.app.user_key import login_key
from mobe.core.app.user_key.issuer import state as issuer_state
from mobe.core.domain.cells.kinds.user.user_key import store as signing_store
from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface
from mobe.core.runtime.agent.home import provisioner as home_provisioner
from mobe.identity import (
    DeviceRecord,
    EncryptionKey,
    IdentityTransactionLock,
    UserKey,
    write_device_record,
)
from mobe.kernel import IdentityTransactionBusy
from mobe.kernel import MachineIdentity, atomic_json_write, ipc_errors

A = MachineIdentity("known", "test", "machine-a")
B = MachineIdentity("known", "test", "machine-b")
UNREADABLE = MachineIdentity("unreadable", "unknown", None)


@pytest.fixture
def completed_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    root = tmp_path / "state"
    operations = OperationService.open(root / "operations")
    owner, issuer, subject = "owner@test.invalid", "https://issuer.test.invalid", "test-sub"
    uid = "12345678123442348234123456789abc"
    atomic_json_write(home / "settings.json", {
        "owner": owner, "identityMode": "oidc", "identityIssuer": issuer, "userId": subject,
    })
    device = DeviceRecord("test-device", owner, "nodekey:server", "nodekey:client",
                          device_uid=uid, name="synthetic-device")
    write_device_record(home, device)
    context = CallContext(Surface(str(home), "test-control", "test-view", "test-route"),
                          phase="bootstrap", caller="local-bootstrap", owner=owner)
    receipt = operations.accept_initialize(context, "initialize-key-0001", "operation-test-init", "receipt-test-init",
                                           promotion=lambda _record: None)
    operations.mark_initialize(context, receipt.operation_id, "completed")
    return home, operations, device, subject


def signing(root, device, subject, reading=A):
    return UserKey.Store(state_dir=root, owner=device.owner, subject=subject,
                         device_uid=device.device_uid, identity=reading)


def test_completed_home_startup_recovers_both_keys_offline(completed_home, monkeypatch):
    home, operations, device, subject = completed_home
    root = operations.root.parent

    def encryption(reading):
        return EncryptionKey.Store(state_dir=root, kind="user", subject=subject,
                                   device_uid=device.device_uid, identity=reading)

    signature, recipient = signing(root, device, subject).ensure(), encryption(A).ensure()
    assert signing(root, device, subject, B).status()["state"] == "quarantined"
    assert encryption(B).status()["state"] == "quarantined"
    monkeypatch.setattr(startup, "machine_identity", lambda: A)
    assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
    assert signing(root, device, subject).status() == signature
    assert encryption(A).status() == recipient


@pytest.mark.parametrize("queried", [False, True], ids=["fresh", "after-status"])
def test_completed_home_startup_reports_missing_without_creating_key(completed_home, monkeypatch, queried):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    keys = signing(root, device, subject)
    if queried:
        assert keys.status()["state"] == "absent"
    calls = []
    ensure = startup.ensure_login_user_key

    def observe(*args, **kwargs):
        outcome = ensure(*args, **kwargs)
        calls.append(outcome)
        return outcome

    monkeypatch.setattr(startup, "ensure_login_user_key", observe)
    monkeypatch.setattr(startup, "machine_identity", lambda: A)
    assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
    assert calls == [{"state": "unavailable", "code": ipc_errors.USER_KEY_ABSENT}]
    assert not (keys.root / "key.json").exists()
    assert not (keys.root / "quarantine").exists()


@pytest.fixture
def retry_scheduler():
    pending = {}

    def schedule(key, generation, delay, callback):
        pending[key] = (generation, delay, callback)
        return True

    scheduler = Mock(schedule=Mock(side_effect=schedule), cancel=Mock(side_effect=lambda key: pending.pop(key, None)))
    scheduler.pending = pending

    def run_next():
        assert len(pending) == 1
        _, (generation, _, callback) = pending.popitem()
        scheduler.schedule.reset_mock()
        callback(generation)

    return scheduler, run_next


@pytest.mark.parametrize("initial", ["fresh", "after-status", "mismatch"])
@pytest.mark.parametrize("delayed", [False, True], ids=["direct", "retry"])
def test_registered_device_signing_recovery_stays_offline(
    completed_home, monkeypatch, retry_scheduler, initial, delayed,
):
    home, operations, device, subject = completed_home
    keys = signing(operations.root.parent, device, subject)
    current = keys.root / "key.json"
    reading = A
    original = None
    if initial == "after-status":
        assert keys.status()["state"] == "absent"
    elif initial == "mismatch":
        keys.ensure()
        original = keys.load_for_signing()
        reading = B
    observed = UNREADABLE if delayed else reading
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    full_key_step = Mock(wraps=startup.ensure_login_user_key)
    scheduler, run_next = retry_scheduler
    encryption_key = Mock(side_effect=[None, {}, {}]) if delayed else Mock(return_value={})
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler,
                                       user_key=full_key_step, encryption_key=encryption_key)
    try:
        assert recovery.run() == "already-complete"
        if delayed:
            with recovery._run_lock:
                run_next()
            run_next()
            encryption_key.assert_not_called()
            observed = reading
            run_next()
            run_next()
            if initial == "mismatch":
                run_next()
            assert encryption_key.call_count == (3 if initial == "mismatch" else 2)
            assert not scheduler.pending
        full_key_step.assert_not_called()
        if original is None:
            assert not current.exists()
        else:
            saved = json.loads(current.read_bytes())
            assert saved["keyId"] == original.key_id
            assert saved["state"] == "quarantined"
            assert (saved["privateKey"] == original.private_key) is True
        assert not (keys.root / "quarantine").exists()
    finally:
        recovery.close()


@pytest.mark.parametrize("result", ["absent", "retired", "quarantined"])
def test_offline_retry_follows_signing_result(completed_home, monkeypatch, retry_scheduler, result):
    home, operations, device, subject = completed_home
    keys = signing(operations.root.parent, device, subject)
    if result != "absent":
        key_id = keys.ensure()["keyId"]
        if result == "retired":
            keys.apply_revocations(frozenset({key_id}))
        else:
            assert signing(operations.root.parent, device, subject, B).status()["state"] == "quarantined"
    before = {path: path.read_bytes() for path in keys.root.rglob("*.json")}
    readings = iter((UNREADABLE, B))
    monkeypatch.setattr(startup, "machine_identity", lambda: next(readings, B))
    scheduler, run_next = retry_scheduler
    full_step = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step)
    try:
        assert recovery.run() == "already-complete"
        delays = []
        while scheduler.pending and len(delays) < 4:
            (_, delay, _), = scheduler.pending.values()
            delays.append(delay)
            run_next()
        assert delays == ([5.0, 10.0, 20.0] if result == "quarantined" else [5.0])
        assert not scheduler.pending
        assert set(keys.root.rglob("*.json")) == before.keys()
        assert all(path.read_bytes() == data for path, data in before.items())
        full_step.assert_not_called()
    finally:
        recovery.close()


@pytest.mark.parametrize("offline_failures", [0, 2, 3])
def test_relogin_gets_a_fresh_retry_budget(completed_home, monkeypatch, retry_scheduler, offline_failures):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    signing(root, device, subject, A).ensure()
    signing(root, device, subject, B).ensure()
    observed = UNREADABLE
    known = MachineIdentity("known", "test", "unrelated-machine")
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    original_read = signing_store.read_private_file
    backup_failures = 0

    def read(path, **kwargs):
        nonlocal backup_failures
        if path.parent.name == "recovery" and backup_failures < offline_failures:
            backup_failures += 1
            raise OSError(errno.EIO, "synthetic backup read failure")
        return original_read(path, **kwargs)

    monkeypatch.setattr(signing_store, "read_private_file", read)
    full_step = Mock(side_effect=[
        {"state": "unavailable", "code": ipc_errors.USER_KEY_QUARANTINED},
        {"state": "bound"},
    ])
    scheduler, run_next = retry_scheduler
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step)
    try:
        if offline_failures:
            assert recovery.run() == "already-complete"
            observed = known
            for _ in range(offline_failures):
                run_next()
            assert backup_failures == offline_failures
            assert bool(scheduler.pending) is (offline_failures == 2)
        observed = UNREADABLE
        recovery.recover_relogin(device.owner)
        (_, initial_delay, _), = scheduler.pending.values()
        observed = known
        run_next()
        if scheduler.pending:
            (_, second_delay, _), = scheduler.pending.values()
            run_next()
        else:
            second_delay = None
        assert full_step.call_count == 2
        assert (initial_delay, second_delay) == (5.0, 10.0)
        assert not scheduler.pending
    finally:
        recovery.close()


@pytest.mark.parametrize("fault", ["current-read", "current-write", "snapshot-read", "directory", "identity"])
def test_offline_recovers_after_temporary_io_failure(completed_home, monkeypatch, retry_scheduler, fault):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    keys = signing(root, device, subject)
    keys.ensure()
    original = keys.load_for_signing()
    assert signing(root, device, subject, B).status()["state"] == "quarantined"
    current = keys.root / "key.json"
    snapshot = issuer_state.IssuerState(state_dir=root, owner=device.owner, subject=subject,
                                        issuer="https://issuer.test.invalid")
    with snapshot.locked():
        snapshot._save(snapshot._empty())
    module, name, target = {
        "current-read": (signing_store, "read_private_file", current),
        "current-write": (signing_store, "_write_key_record", current),
        "snapshot-read": (issuer_state, "read_private_file", snapshot.path),
        "directory": (home_provisioner, "private_metadata_violation", keys.root),
        "identity": (login_key, "read_onboarding_subject", home),
    }[fault]
    fail_once = io_failure_at(getattr(module, name), target)
    monkeypatch.setattr(module, name, fail_once)
    observed = iter((UNREADABLE, A, A))
    monkeypatch.setattr(startup, "machine_identity", lambda: next(observed))
    scheduler, run_next = retry_scheduler
    full_step = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step)
    try:
        assert recovery.run() == "already-complete"
        before = current.read_bytes()
        run_next()
        assert (current.read_bytes() == before) is True
        run_next()
        assert_key_restored(lambda _: keys, A, original)
        assert not scheduler.pending
        full_step.assert_not_called()
    finally:
        recovery.close()


def io_failure_at(read, target):
    failed = False

    def fail(path, *args, **kwargs):
        nonlocal failed
        if path == target and not failed:
            failed = True
            raise OSError(errno.EIO, "synthetic read or write failure")
        return read(path, *args, **kwargs)

    return fail


@pytest.mark.parametrize("fault", ["device", "journal"])
def test_relogin_read_failure_keeps_offline_retry(completed_home, monkeypatch, retry_scheduler, fault):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    keys = signing(root, device, subject)
    keys.ensure()
    original = keys.load_for_signing()
    assert signing(root, device, subject, B).status()["state"] == "quarantined"
    observed = UNREADABLE
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    scheduler, run_next = retry_scheduler
    full_step = Mock()
    journal_reader = Mock(wraps=startup.journal.read_journal)
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step,
                                       journal_reader=journal_reader)
    try:
        assert recovery.run() == "already-complete"
        pending = dict(scheduler.pending)
        with monkeypatch.context() as patch:
            if fault == "device":
                device_record = home / "state" / "tailcat" / "device.json"
                patch.setattr(Path, "read_bytes", io_failure_at(Path.read_bytes, device_record))
            else:
                patch.setattr(journal_reader, "side_effect", OSError(errno.EIO, "synthetic journal read failure"))
            with pytest.raises(OSError, match="synthetic"):
                recovery.recover_relogin(device.owner)
        assert scheduler.pending == pending
        scheduler.cancel.assert_not_called()
        observed = A
        run_next()
        assert_key_restored(lambda _: keys, A, original)
        assert not scheduler.pending
        full_step.assert_not_called()
    finally:
        recovery.close()


def test_successful_relogin_cancels_pending_key_retry(completed_home, monkeypatch, retry_scheduler):
    home, operations, device, _ = completed_home
    observed = UNREADABLE
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    scheduler, _ = retry_scheduler
    full_step = Mock(return_value={"state": "bound"})
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step)
    try:
        recovery.recover_relogin(device.owner)
        key, (generation, _, callback) = next(iter(scheduler.pending.items()))
        observed = A
        recovery.recover_relogin(device.owner)
        callback(generation)
        full_step.assert_called_once()
        scheduler.cancel.assert_called_once_with(key)
        assert not scheduler.pending
    finally:
        recovery.close()


@pytest.mark.parametrize("raises", [False, True], ids=["refused", "raised"])
def test_failed_schedule_releases_retry_slot(completed_home, monkeypatch, retry_scheduler, raises):
    home, operations, device, _ = completed_home
    observed = UNREADABLE
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    scheduler, run_next = retry_scheduler
    schedule = scheduler.schedule.side_effect
    def fail_once(*args):
        scheduler.schedule.side_effect = schedule
        if raises:
            raise RuntimeError("synthetic timer failure")
        return False

    scheduler.schedule.side_effect = fail_once
    full_step = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step)
    try:
        assert recovery.run() == "already-complete"
        assert scheduler.schedule.call_count == 2
        observed = A
        run_next()
        full_step.assert_not_called()
        assert not scheduler.pending
    finally:
        recovery.close()


def restart(completed_home, monkeypatch, reading):
    home, operations, _, _ = completed_home
    with monkeypatch.context() as patch:
        patch.setattr(startup, "machine_identity", lambda: reading)
        reopened = OperationService.open(operations.root)
        assert startup.ServingRecovery(operations=reopened, home=home).run() == "already-complete"


@pytest.fixture
def switchback_keys(completed_home):
    _, operations, device, subject = completed_home

    def open_keys(reading):
        return signing(operations.root.parent, device, subject, reading)

    keys = open_keys(A)
    keys.ensure()
    original = keys.load_for_signing()
    other = open_keys(B)
    other.ensure()
    return open_keys, original, other.load_for_signing()


def assert_key_restored(open_keys, reading, expected):
    restored = open_keys(reading).load_for_signing()
    assert restored.public() == expected.public()
    assert (restored.private_key == expected.private_key) is True


@pytest.mark.parametrize("keep_current", [False, True], ids=["backup-only", "switchback"])
def test_startup_restores_backup_and_archives_the_displaced_key(completed_home, switchback_keys, monkeypatch,
                                                               keep_current):
    open_keys, original, displaced = switchback_keys
    keys = open_keys(A)
    if not keep_current:
        (keys.root / "key.json").unlink()
    quarantine = keys.root / "quarantine"
    originals = {path: path.read_bytes() for path in quarantine.glob("*.json")}

    restart(completed_home, monkeypatch, A)

    assert_key_restored(open_keys, A, original)
    saved = list((quarantine / "recovery").iterdir())
    added_archives = set(quarantine.glob("*.json")) - originals.keys()
    assert all(path.read_bytes() == data for path, data in originals.items())
    if keep_current:
        assert len(saved) == 1
        backup = json.loads(saved[0].read_bytes())
        assert backup["keyId"] == displaced.key_id
        assert backup["state"] == "quarantined"
        assert (backup.get("privateKey") == displaced.private_key) is True
        archive, = added_archives
        public = json.loads(archive.read_bytes())
        assert public == {**displaced.disk(include_private=False), "state": "quarantined"}
    else:
        assert not saved
        assert not added_archives


def test_startup_switches_back_to_both_original_keys_without_login(completed_home, switchback_keys, monkeypatch):
    open_keys, original, displaced = switchback_keys
    root = open_keys(A).root
    for reading, expected in ((A, original), (B, displaced), (A, original)):
        restart(completed_home, monkeypatch, reading)
        assert_key_restored(open_keys, reading, expected)
        before = {path: path.read_bytes() for path in root.rglob("*.json")}
        restart(completed_home, monkeypatch, reading)
        assert_key_restored(open_keys, reading, expected)
        assert set(root.rglob("*.json")) == before.keys()
        assert all(path.read_bytes() == data for path, data in before.items())


class StartupInterrupted(BaseException):
    pass


@pytest.mark.parametrize("phase", ["quarantined", "before-backup", "saved", "scrubbed", "archived", "installed"])
def test_interrupted_startup_switchback_preserves_both_keys(completed_home, switchback_keys, monkeypatch, phase):
    open_keys, original, displaced = switchback_keys
    root = open_keys(A).root
    write = signing_store._write_key_record

    def interrupt(path, document):
        if document["keyId"] == displaced.key_id:
            if path.parent.name == "recovery":
                if phase == "before-backup":
                    raise StartupInterrupted
                step = "saved"
            elif path.parent.name == "quarantine":
                step = "archived"
            elif path == root / "key.json":
                step = "quarantined" if "privateKey" in document else "scrubbed"
            else:
                step = None
        elif path == root / "key.json" and document["keyId"] == original.key_id:
            step = "installed"
        else:
            step = None
        write(path, document)
        if phase == step:
            raise StartupInterrupted

    with monkeypatch.context() as patch:
        patch.setattr(signing_store, "_write_key_record", interrupt)
        with pytest.raises(StartupInterrupted):
            restart(completed_home, patch, A)

    for reading, expected in ((A, original), (B, displaced), (A, original)):
        restart(completed_home, monkeypatch, reading)
        assert_key_restored(open_keys, reading, expected)


@pytest.mark.parametrize("unreadable_copy", ["candidate", "displaced"])
def test_interrupted_switchback_retries_an_unreadable_copy(
    completed_home, switchback_keys, monkeypatch, retry_scheduler, unreadable_copy,
):
    home, operations, _, _ = completed_home
    open_keys, original, displaced = switchback_keys
    root = open_keys(A).root
    monkeypatch.setattr(signing_store, "datetime", Mock(now=Mock(return_value=datetime.now(UTC))))
    write = signing_store._write_key_record

    def interrupt(path, document):
        write(path, document)
        if path.parent.name == "recovery" and document["keyId"] == displaced.key_id:
            raise StartupInterrupted

    with monkeypatch.context() as patch:
        patch.setattr(signing_store, "_write_key_record", interrupt)
        with pytest.raises(StartupInterrupted):
            restart(completed_home, patch, A)
    before = {path: path.read_bytes() for path in root.rglob("*.json")}
    unreadable = original if unreadable_copy == "candidate" else displaced
    failed_copy, = (path for path in before if path.parent.name == "recovery"
                    and json.loads(before[path])["keyId"] == unreadable.key_id)
    monkeypatch.setattr(signing_store, "read_private_file", io_failure_at(signing_store.read_private_file, failed_copy))
    readings = iter((UNREADABLE, A, A))
    monkeypatch.setattr(startup, "machine_identity", lambda: next(readings))
    scheduler, run_next = retry_scheduler
    recovery = startup.ServingRecovery(operations=OperationService.open(operations.root), home=home, scheduler=scheduler)
    try:
        assert recovery.run() == "already-complete"
        run_next()
        assert set(root.rglob("*.json")) == before.keys()
        assert all(path.read_bytes() == data for path, data in before.items())
        run_next()
        assert_key_restored(open_keys, A, original)
        assert not scheduler.pending
    finally:
        recovery.close()
    restart(completed_home, monkeypatch, B)
    assert_key_restored(open_keys, B, displaced)


@pytest.mark.parametrize(("full", "reopen", "b_is_oldest"), [
    (False, "matching", True), (False, "unrelated", True), (True, "matching", True),
    (True, "original", True), (True, "unrelated", True), (True, "login", True),
    (True, "unrelated", False), (True, "login", False),
])
def test_interrupted_switchback_reserves_scrubbed_current_backup(
    completed_home, monkeypatch, full, reopen, b_is_oldest,
):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    c = MachineIdentity("known", "test", "machine-c")
    d = MachineIdentity("known", "test", "machine-d")
    e = MachineIdentity("known", "test", "machine-e")
    instant = datetime(2026, 12, 22, tzinfo=UTC)
    monkeypatch.setattr(signing_store, "datetime", Mock(now=lambda _tz: instant))

    def open_keys(reading):
        return signing(root, device, subject, reading)

    originals = {}
    order = (A, B, c, d) if b_is_oldest else (A, c, B, d)
    for reading in order if full else order[:-1]:
        keys = open_keys(reading)
        keys.ensure()
        originals[reading.fingerprint] = keys.load_for_signing()
        instant += timedelta(seconds=1)
    original = originals[A.fingerprint]
    displaced = originals[B.fingerprint]
    restart(completed_home, monkeypatch, A)
    assert_key_restored(open_keys, A, original)
    current = open_keys(A).root / "key.json"
    recovery_dir = current.parent / "quarantine" / "recovery"

    def recovery_ids():
        records = [json.loads(path.read_bytes()) for path in recovery_dir.iterdir()]
        assert all("privateKey" in record for record in records)
        assert len(records) == len({record["keyId"] for record in records})
        return {record["keyId"] for record in records}

    before = {record.key_id for record in originals.values()} - {original.key_id}
    assert recovery_ids() == before
    write = signing_store._write_key_record

    def interrupt(path, document):
        write(path, document)
        if path == current and document["keyId"] == original.key_id and "privateKey" not in document:
            raise StartupInterrupted

    with monkeypatch.context() as patch:
        patch.setattr(signing_store, "_write_key_record", interrupt)
        with pytest.raises(StartupInterrupted):
            restart(completed_home, patch, B)

    scrubbed = json.loads(current.read_bytes())
    assert scrubbed["keyId"] == original.key_id
    assert scrubbed["state"] == "quarantined"
    assert "privateKey" not in scrubbed
    assert recovery_ids() == before | {original.key_id}

    if reopen == "matching":
        restart(completed_home, monkeypatch, B)
        assert_key_restored(open_keys, B, displaced)
        expected = (before - {displaced.key_id}) | {original.key_id}
    elif reopen == "original":
        restart(completed_home, monkeypatch, A)
        assert_key_restored(open_keys, A, original)
        expected = before
    else:
        if reopen == "login":
            assert startup.ensure_login_user_key(home, root, device.owner, device, e)["state"] == "unbound"
        else:
            restart(completed_home, monkeypatch, e)
            assert json.loads(current.read_bytes()) == scrubbed
        expected = before | {original.key_id}
        if full:
            evicted = displaced if b_is_oldest else originals[c.fingerprint]
            expected.remove(evicted.key_id)
    assert recovery_ids() == expected
    assert len(expected) <= 3

    restart(completed_home, monkeypatch, A)
    assert_key_restored(open_keys, A, original)
    restart(completed_home, monkeypatch, B)
    if b_is_oldest and full and reopen in {"unrelated", "login"}:
        assert displaced.key_id not in recovery_ids()
        with pytest.raises(UserKey.Error) as refused:
            open_keys(B).load_for_signing()
        assert refused.value.code == ipc_errors.USER_KEY_QUARANTINED
    else:
        assert_key_restored(open_keys, B, displaced)


def test_repeated_copied_home_startup_only_changes_the_quarantine_marker(completed_home, monkeypatch, tmp_path):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    source = tmp_path / "source"
    for index in range(4):
        reading = MachineIdentity("known", "test", f"source-{index}")
        signing(source, device, subject, reading).ensure()
    keys = signing(root, device, subject, B)
    shutil.copytree(source / "identity", root / "identity")
    before = {path.relative_to(keys.root): path.read_bytes() for path in keys.root.rglob("*.json")}
    monkeypatch.setattr(startup, "machine_identity", lambda: B)

    for _ in range(2):
        assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
        after = {path.relative_to(keys.root): path.read_bytes() for path in keys.root.rglob("*.json")}
        assert after.keys() == before.keys()
        assert all(after[path] == (data.replace(b'"state": "unbound"', b'"state": "quarantined"')
                                   if path.name == "key.json" else data) for path, data in before.items())


def test_startup_does_not_reuse_identity_lock_held_by_another_thread(completed_home, monkeypatch):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    keys = signing(root, device, subject)
    keys.ensure()
    signing(root, device, subject, B).status()
    current = keys.root / "key.json"
    before = current.read_bytes()
    held = Event()
    release = Event()

    def holder():
        with IdentityTransactionLock.acquire(home, timeout=0):
            held.set()
            assert release.wait(timeout=10)

    monkeypatch.setattr(startup, "_KEY_LOCK_SECONDS", 0)
    monkeypatch.setattr(startup, "machine_identity", lambda: A)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(holder)
        try:
            assert held.wait(timeout=5)
            assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
            assert current.read_bytes() == before
            assert not (root / "identity" / "encryption-keys").exists()
        finally:
            release.set()
        future.result(timeout=5)
    assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
    assert json.loads(current.read_bytes())["state"] == "unbound"


def test_ready_hook_can_use_the_launch_owners_identity_transaction(completed_home, monkeypatch):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    keys = signing(root, device, subject)
    original = keys.ensure()
    signing(root, device, subject, B).status()
    monkeypatch.setattr(startup, "_KEY_LOCK_SECONDS", 0)
    monkeypatch.setattr(startup, "machine_identity", lambda: A)
    gateway = ServingOnboardingGateway(operations=operations, home=home, state_dir=root)
    entered, release = Event(), Event()
    ensure = startup.ensure_login_user_key

    def pause_signing_step(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=10)
        return ensure(*args, **kwargs)

    class PidFile:
        def _write_pid_file(self):
            pass

    class Application(_OnboardingAssemblyMixin, PidFile):
        def _assemble_onboarding(self):
            pass

    launch = daemon_startup._StartupIdentityTransaction(IdentityTransactionLock.acquire(home, timeout=0).detach())
    app = Application()
    app._onboarding_port = gateway
    app._startup_identity_transaction = launch
    monkeypatch.setattr(startup, "ensure_login_user_key", pause_signing_step)
    try:
        app._write_pid_file()
        assert entered.wait(timeout=5)
        launch.close()
        with launch.borrow() as held:
            assert not held
        with pytest.raises(IdentityTransactionBusy):
            IdentityTransactionLock.acquire(home, timeout=0).close()
    finally:
        release.set()
        launch.close()
        assert gateway._recovery.join(5)
    with IdentityTransactionLock.acquire(home, timeout=0):
        assert keys.load_for_signing().public() == original


@pytest.mark.parametrize("startup_path", ["direct", "retry", "retry-after-key-failure"])
def test_serving_gateway_uses_binding_callback_after_device_provisioning(
    completed_home, monkeypatch, retry_scheduler, startup_path,
):
    home, operations, device, _ = completed_home
    (home / "state" / "tailcat" / "device.json").unlink()
    calls = []

    def binding(**settings):
        assert settings["lock_held"] is True

        def step(*args):
            calls.append(args)
            if startup_path == "retry-after-key-failure" and len(calls) == 1:
                return {"state": "unavailable", "code": ipc_errors.USER_KEY_QUARANTINED}
            return {"state": "bound"}

        return step

    def provision(*, home, owner):
        assert owner == device.owner
        write_device_record(home, device)
        return device

    from mobe.core.app.user_key.issuer import bridge

    monkeypatch.setattr(bridge, "login_user_key_step", binding)
    readings = iter(()) if startup_path == "direct" else iter((UNREADABLE,))
    monkeypatch.setattr(startup, "machine_identity", lambda: next(readings, A))
    provisioner = Mock(ensure=Mock(side_effect=provision))
    scheduler, run_next = retry_scheduler
    gateway = ServingOnboardingGateway(operations=operations, home=home, state_dir=operations.root.parent,
                                       provisioner=provisioner, identity_factory=lambda: None,
                                       profile_resolver=lambda _: None, transport=object(), scheduler=scheduler)
    try:
        if startup_path == "direct":
            assert gateway._recovery.run() == "nothing-to-resume"
        else:
            assert gateway._recovery.run() == "device-failed"
            run_next()
            if startup_path == "retry-after-key-failure":
                run_next()
        count = 2 if startup_path == "retry-after-key-failure" else 1
        assert calls == [(home, operations.root.parent, device.owner, device, A)] * count
        provisioner.ensure.assert_called_once_with(home=home, owner=device.owner)
        scheduler.schedule.assert_not_called()
    finally:
        gateway.close()


@pytest.mark.parametrize("relogin", [False, True], ids=["device-arrives-before-retry", "relogin"])
def test_startup_retry_requires_provisioning_or_login_to_use_full_key_step(
    completed_home, monkeypatch, retry_scheduler, relogin,
):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    if not relogin:
        (home / "state" / "tailcat" / "device.json").unlink()
    observed = UNREADABLE
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    scheduler, run_next = retry_scheduler
    key_step = Mock(wraps=startup.ensure_login_user_key)
    provisioner = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler,
                                       provisioner=provisioner, user_key=key_step)
    try:
        if relogin:
            assert recovery.run() == "already-complete"
            recovery.recover_relogin(device.owner)
        else:
            assert recovery.run() == "device-failed"
            write_device_record(home, device)
        observed = A
        run_next()
        provisioner.ensure.assert_not_called()
        current = signing(root, device, subject).root / "key.json"
        if relogin:
            key_step.assert_called_once_with(home, root, device.owner, device, A)
            assert current.exists()
        else:
            key_step.assert_not_called()
            assert not current.exists()
    finally:
        recovery.close()
