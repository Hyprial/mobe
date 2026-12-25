import errno
import json
import shutil
import sqlite3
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
from mobe.core.domain.cells.kinds.user.user_key.storage import legacy as legacy_store
from mobe.core.domain.cells.kinds.user.user_key.storage.signing import SigningRows
from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface
from mobe.core.domain.cells.kinds.user.user_key.storage import database as database_module
from mobe.identity import (
    DeviceRecord,
    EncryptionKey,
    IdentityTransactionLock,
    UserKey,
    write_device_record,
)
from mobe.kernel import IdentityTransactionBusy
from mobe.kernel import MachineIdentity, atomic_json_write, ipc_errors
from tests.support.user_keys import (
    current_signing,
    database,
    day,
    drop_signing,
    encryption_rows,
    forget_database,
    OldFiles,
    saved_signing,
    signing_rows,
    signing_view,
)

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


def without_private(row):
    return {name: value for name, value in row.items() if name != "private_key"}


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
    none = not signing_rows(root)
    assert none and not keys.root.exists()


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
    root = operations.root.parent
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
        count = len(signing_rows(root))
        if original is None:
            assert count == 0
        else:
            saved = current_signing(root)
            key_id, state = saved["key_id"], saved["state"]
            same_private_key = saved["private_key"] == original.private_key
            assert (count, key_id, state) == (1, original.key_id, "quarantined")
            assert same_private_key
        assert not keys.root.exists()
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
    before = signing_rows(operations.root.parent)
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
        unchanged = signing_rows(operations.root.parent) == before
        assert unchanged and not list(keys.root.rglob("*.json"))
        full_step.assert_not_called()
    finally:
        recovery.close()


@pytest.mark.parametrize("offline_failures", [0, 2, 3])
def test_relogin_gets_a_fresh_retry_budget(completed_home, monkeypatch, retry_scheduler, offline_failures):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    signing(root, device, subject, A).ensure()
    signing(root, device, subject, B).ensure()
    old = OldFiles(root, device.owner)
    old.write_current(current_signing(root))
    old.write_copy(saved_signing(root)[0])
    forget_database(root)
    observed = UNREADABLE
    known = MachineIdentity("known", "test", "unrelated-machine")
    monkeypatch.setattr(startup, "machine_identity", lambda: observed)
    original_read = legacy_store.read_private_file
    backup_failures = 0

    def read(path, **kwargs):
        nonlocal backup_failures
        if path.parent.name == "recovery" and backup_failures < offline_failures:
            backup_failures += 1
            raise OSError(errno.EIO, "synthetic backup read failure")
        return original_read(path, **kwargs)

    monkeypatch.setattr(legacy_store, "read_private_file", read)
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
    snapshot = issuer_state.IssuerState(state_dir=root, owner=device.owner, subject=subject,
                                        issuer="https://issuer.test.invalid")
    with snapshot.locked():
        snapshot._save(snapshot._empty())
    if fault in ("current-read", "current-write"):
        name = "current" if fault == "current-read" else "install"
        monkeypatch.setattr(SigningRows, name, database_failure_once(getattr(SigningRows, name)))
    else:
        module, name, target = {
            "snapshot-read": (issuer_state, "read_private_file", snapshot.path),
            "directory": (database_module, "secure_private_directory", database(root).parent),
            "identity": (login_key, "read_onboarding_subject", home),
        }[fault]
        monkeypatch.setattr(module, name, io_failure_at(getattr(module, name), target))
    observed = iter((UNREADABLE, A, A))
    monkeypatch.setattr(startup, "machine_identity", lambda: next(observed))
    scheduler, run_next = retry_scheduler
    full_step = Mock()
    recovery = startup.ServingRecovery(operations=operations, home=home, scheduler=scheduler, user_key=full_step,
                                       encryption_key=Mock(return_value={}))
    try:
        assert recovery.run() == "already-complete"
        before = signing_rows(root)
        run_next()
        unchanged = signing_rows(root) == before
        assert unchanged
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


def database_failure_once(step):
    failed = False

    def fail(rows, *args, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            error = sqlite3.OperationalError("synthetic database failure")
            error.sqlite_errorcode = sqlite3.SQLITE_IOERR
            raise error
        return step(rows, *args, **kwargs)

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
    same = restored.private_key == expected.private_key
    assert same


@pytest.mark.parametrize("keep_current", [False, True], ids=["backup-only", "switchback"])
def test_startup_restores_backup_and_archives_the_displaced_key(completed_home, switchback_keys, monkeypatch,
                                                               keep_current):
    open_keys, original, displaced = switchback_keys
    root = completed_home[1].root.parent
    if not keep_current:
        drop_signing(root, displaced.key_id)

    restart(completed_home, monkeypatch, A)

    assert_key_restored(open_keys, A, original)
    others = [row for row in signing_rows(root) if not row["is_current"]]
    if keep_current:
        [backup] = others
        same_private_key = backup["private_key"] == displaced.private_key
        public = (backup["key_id"], backup["public_key"], backup["state"])
        assert public == (displaced.key_id, displaced.public_key, "quarantined")
        assert same_private_key and backup["set_aside_on"] is not None
    else:
        count = len(others)
        assert count == 0


def test_startup_switches_back_to_both_original_keys_without_login(completed_home, switchback_keys, monkeypatch):
    open_keys, original, displaced = switchback_keys
    root = completed_home[1].root.parent
    for reading, expected in ((A, original), (B, displaced), (A, original)):
        restart(completed_home, monkeypatch, reading)
        assert_key_restored(open_keys, reading, expected)
        before = signing_rows(root)
        restart(completed_home, monkeypatch, reading)
        assert_key_restored(open_keys, reading, expected)
        unchanged = signing_rows(root) == before
        assert unchanged


class StartupInterrupted(BaseException):
    pass


@pytest.mark.parametrize("phase", ["quarantined", "set-aside", "installed", "pruned"])
def test_interrupted_startup_switchback_preserves_both_keys(completed_home, switchback_keys, monkeypatch, phase):
    open_keys, original, displaced = switchback_keys
    root = completed_home[1].root.parent
    name = {"quarantined": "update", "set-aside": "set_aside", "installed": "install", "pruned": "prune"}[phase]
    step = getattr(SigningRows, name)
    interrupted = []

    def interrupt(rows, *args, **kwargs):
        step(rows, *args, **kwargs)
        if phase != "pruned" or kwargs.get("count", True):
            interrupted.append(True)
            raise StartupInterrupted

    before = signing_rows(root)
    with monkeypatch.context() as patch:
        patch.setattr(SigningRows, name, interrupt)
        with pytest.raises(StartupInterrupted):
            restart(completed_home, patch, A)
    unchanged = signing_rows(root) == before
    assert interrupted and unchanged

    for reading, expected in ((A, original), (B, displaced), (A, original)):
        restart(completed_home, monkeypatch, reading)
        assert_key_restored(open_keys, reading, expected)


def private_halves(root, old):
    """Every private half still held, by the database or by a file of an earlier version."""
    held = {row["private_key"] for row in signing_rows(root) if row["private_key"]}
    for path in old.root.rglob("*.json"):
        held.add(json.loads(path.read_bytes()).get("privateKey"))
    return held - {None}


@pytest.mark.parametrize("unreadable_copy", ["candidate", "displaced"])
def test_interrupted_switchback_retries_an_unreadable_copy(
    completed_home, switchback_keys, monkeypatch, retry_scheduler, unreadable_copy,
):
    home, operations, device, _ = completed_home
    open_keys, original, displaced = switchback_keys
    root = operations.root.parent
    rows = {row["key_id"]: row for row in signing_rows(root)}
    old = OldFiles(root, device.owner)
    old.write_current(rows[displaced.key_id], state="quarantined")
    copies = {key.key_id: old.write_copy(rows[key.key_id]) for key in (original, displaced)}
    forget_database(root)
    unreadable = original if unreadable_copy == "candidate" else displaced
    monkeypatch.setattr(legacy_store, "read_private_file",
                        io_failure_at(legacy_store.read_private_file, copies[unreadable.key_id]))
    readings = iter((UNREADABLE, A, A))
    monkeypatch.setattr(startup, "machine_identity", lambda: next(readings))
    scheduler, run_next = retry_scheduler
    recovery = startup.ServingRecovery(operations=OperationService.open(operations.root), home=home, scheduler=scheduler)
    try:
        assert recovery.run() == "already-complete"
        run_next()
        nothing_lost = {original.private_key, displaced.private_key} <= private_halves(root, old)
        assert nothing_lost and copies[unreadable.key_id].exists()
        if unreadable_copy == "candidate":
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

    def recovery_ids():
        rows = [row for row in signing_rows(root) if row["set_aside_on"] is not None]
        complete = all(row["private_key"] for row in rows)
        assert complete
        return {row["key_id"] for row in rows}

    before = {record.key_id for record in originals.values()} - {original.key_id}
    assert recovery_ids() == before
    rows = signing_rows(root)
    old = OldFiles(root, device.owner)
    age = (day() - instant.date()).days
    for row in rows:
        if row["key_id"] == original.key_id:
            old.write_current(row, state="quarantined", private_key=None)
        old.write_copy(row, age=age)
    forget_database(root)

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
            marker = signing_view(root)
            assert (marker["key_id"], marker["state"]) == (original.key_id, "quarantined")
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
    before = signing_rows(root)
    expected = [{**row, "state": "quarantined"} if row["is_current"] else row for row in before]
    monkeypatch.setattr(startup, "machine_identity", lambda: B)

    for _ in range(2):
        assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
        only_the_marker = signing_rows(root) == expected
        assert only_the_marker and not list(keys.root.rglob("*.json"))


def test_startup_does_not_reuse_identity_lock_held_by_another_thread(completed_home, monkeypatch):
    home, operations, device, subject = completed_home
    root = operations.root.parent
    keys = signing(root, device, subject)
    keys.ensure()
    signing(root, device, subject, B).status()
    before = signing_rows(root)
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
            unchanged = signing_rows(root) == before
            assert unchanged
            count = len(encryption_rows(root))
            assert count == 0
        finally:
            release.set()
        future.result(timeout=5)
    assert startup.ServingRecovery(operations=operations, home=home).run() == "already-complete"
    assert signing_view(root)["state"] == "unbound"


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
        created = current_signing(root) is not None
        if relogin:
            key_step.assert_called_once_with(home, root, device.owner, device, A)
            assert created
        else:
            key_step.assert_not_called()
            assert not created
    finally:
        recovery.close()
