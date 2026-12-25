"""Key files of earlier versions move into the database once, and go only after a read-back (#1732)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.user.user_key.encryption import store as encryption
from mobe.core.domain.cells.kinds.user.user_key.storage import legacy
from mobe.core.domain.cells.kinds.user.user_key.storage.signing import SigningRows
from mobe.core.domain.cells.kinds.user.user_key.store import Store
from mobe.kernel import harden_private_path, write_private_file_atomic
from tests.support.user_keys import (
    current_signing, database, day, encryption_rows, forget_database, hidden, revoked_signing, saved_signing, signing_rows, snapshot,
)
from tests.support.windows_suite.private_paths import make_nonprivate


class Interrupted(BaseException):
    """Stands for the process ending at this point."""


def contents(files):
    return {path: hidden(path.read_bytes()) for path in files.root.rglob("*") if path.is_file()}


def test_a_home_of_an_earlier_version_keeps_every_key(old):
    assert old.store(old.b).ensure() == old.active
    assert not old.files.current.exists() and not old.files.quarantine.exists()
    assert current_signing(old.root)["key_id"] == old.active["keyId"]
    saved, = saved_signing(old.root)
    assert (saved["key_id"], hidden(saved["private_key"])) == (old.saved["key_id"], hidden(old.saved["private_key"]))
    assert saved["set_aside_on"] == day(4).isoformat()
    assert old.store().ensure() == old.original


@pytest.mark.parametrize("call", ["load_for_signing", "status", "ensure_absent_only"])
def test_any_first_use_moves_the_current_key(old, call):
    getattr(old.store(old.b), call)()
    assert not old.files.current.exists()
    assert hidden(current_signing(old.root)["private_key"]) == hidden(old.current["private_key"])
    assert old.copy.exists()
    assert old.store().ensure() == old.original


def test_stopping_before_the_commit_leaves_the_files_for_the_next_start(old, monkeypatch):
    before = contents(old.files)
    adopt = SigningRows.adopt

    def stop(*args):
        adopt(*args)
        raise Interrupted

    with monkeypatch.context() as patch:
        patch.setattr(SigningRows, "adopt", stop)
        with pytest.raises(Interrupted):
            old.store(old.b).ensure()
    assert contents(old.files) == before and signing_rows(old.root) == []
    assert old.store(old.b).ensure() == old.active
    assert old.store().ensure() == old.original


def test_stopping_after_the_commit_continues_and_overwrites_nothing(old, monkeypatch):
    before = contents(old.files)

    def stop(*_args):
        raise Interrupted

    with monkeypatch.context() as patch:
        patch.setattr(legacy.LegacySigningFiles, "remove", stop)
        with pytest.raises(Interrupted):
            old.store(old.b).ensure()
    assert contents(old.files) == before
    old.store(old.b).mark_bound(old.active["keyId"])
    assert current_signing(old.root)["state"] == "bound"
    assert old.store(old.b).ensure()["state"] == "bound"
    assert not old.files.current.exists() and not old.files.quarantine.exists()
    assert old.store().ensure() == old.original


def test_a_read_back_that_differs_keeps_the_files(old, monkeypatch):
    before = contents(old.files)
    adopt = SigningRows.adopt

    def altered(self, found, today):
        adopt(self, found, today)
        self._connection.execute("UPDATE signing_keys SET created_at = 'altered'")

    with monkeypatch.context() as patch:
        patch.setattr(SigningRows, "adopt", altered)
        old.refused(old.store(old.b).ensure)
    assert contents(old.files) == before
    old.refused(old.store(old.b).ensure)
    assert contents(old.files) == before


def test_a_file_that_cannot_be_removed_is_tried_again(old, monkeypatch, caplog):
    unlink = Path.unlink

    def fail(path, *args, **kwargs):
        if path == old.files.current:
            raise PermissionError("injected detail")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        assert old.store(old.b).ensure() == old.active
        assert old.files.current.exists()
    assert "cleanup failed" in caplog.text and "injected detail" not in caplog.text
    leaked = old.current["private_key"] in caplog.text or str(old.root) in caplog.text
    assert not leaked
    assert old.store(old.b).ensure() == old.active
    assert not old.files.current.exists()


def test_a_key_made_by_an_earlier_version_later_does_not_replace_the_database(old):
    keys = old.store(old.b)
    assert keys.ensure() == old.active
    before = hidden(current_signing(old.root))
    elsewhere = old.root.parent / "later"
    Store(state_dir=elsewhere, owner=old.current["owner"], subject="test-sub",
          device_uid="test-device", identity=old.b).ensure()
    later, = signing_rows(elsewhere)
    old.files.write_current(later)
    assert keys.ensure() == old.active
    assert hidden(current_signing(old.root)) == before
    assert not old.files.current.exists()
    assert hidden(later["private_key"]) in {hidden(row["private_key"]) for row in saved_signing(old.root)}


@pytest.mark.parametrize("kind", ["owner", "name", "pair", "symlink", "hardlink", "date", "damaged"])
def test_an_invalid_copy_is_neither_used_nor_removed(old, tmp_path, caplog, kind):
    saved, value = old.copy, json.loads(old.copy.read_text())
    alternate = tmp_path / "protected-fixture"
    if kind == "owner":
        write_private_file_atomic(saved, json.dumps({**value, "owner": "other@test.invalid"}).encode())
    elif kind == "name":
        saved = saved.rename(saved.with_name(f"{day():%Y%m%d}-ed25519-{'0' * 32}.json"))
    elif kind == "pair":
        value["privateKey"] = old.current["private_key"]
        write_private_file_atomic(saved, json.dumps(value).encode())
    elif kind in {"symlink", "hardlink"}:
        saved.rename(alternate)
        (saved.symlink_to if kind == "symlink" else saved.hardlink_to)(alternate)
    elif kind == "date":
        saved = saved.rename(saved.with_name("99999999" + saved.name[8:]))
    else:
        write_private_file_atomic(saved, b"{")
    before = hidden(saved.read_bytes())
    assert old.store().ensure() != old.original
    assert saved.exists() and hidden(saved.read_bytes()) == before
    assert caplog.text.count("not valid copies of this account's key") == 1
    caplog.clear()
    old.store().ensure()
    assert saved.exists() and "not valid copies" not in caplog.text
    assert hidden(old.saved["private_key"]) not in {hidden(row["private_key"]) for row in signing_rows(old.root)}


@pytest.mark.parametrize(("age", "restored"), [(30, True), (31, False), (-1, False)])
def test_a_moved_copy_keeps_its_own_date(old, age, restored):
    old.copy.unlink()
    old.files.write_copy(old.saved, age=age)
    assert old.store(old.b).ensure() == old.active
    assert (old.store().ensure() == old.original) == restored


def test_a_switch_an_earlier_version_did_not_finish_is_recovered(old):
    """The old order was: write the copy, clear the current file, then write the new key."""
    old.files.write_current(old.saved, state="quarantined", private_key=None)
    for _ in range(2):
        old.refused(lambda: old.store(old.b).ensure(existing_only=True))
    assert old.store().ensure(existing_only=True) == old.original


@pytest.mark.parametrize("fault", ["not-private", "io-error"])
def test_a_copy_that_cannot_be_read_yet_stops_a_replacement_and_moves_later(old, monkeypatch, caplog, fault):
    keys = old.store()
    before = hidden(old.copy.read_bytes())
    read = legacy.read_private_file

    def fail(path, **kwargs):
        if path == old.copy:
            raise OSError("injected")
        return read(path, **kwargs)

    with monkeypatch.context() as patch:
        if fault == "io-error":
            patch.setattr(legacy, "read_private_file", fail)
        else:
            make_nonprivate(old.copy)
        old.refused(keys.ensure)
        old.refused(lambda: keys.ensure(existing_only=True))
        assert old.store(old.b).ensure() == old.active
    assert hidden(old.copy.read_bytes()) == before
    assert "user key recovery copy" in caplog.text and "kept" in caplog.text and "injected" not in caplog.text
    harden_private_path(old.copy, mode=0o600)
    assert keys.ensure() == old.original
    assert not old.copy.exists()


def test_an_unread_copy_postpones_the_count_limit(old):
    others = []
    for index in range(4):
        elsewhere = old.root.parent / f"fixture-{index}"
        Store(state_dir=elsewhere, owner=old.current["owner"], subject="test-sub",
              device_uid="test-device", identity=old.a).ensure()
        row, = signing_rows(elsewhere)
        others.append(row["key_id"])
        old.files.write_copy(row, age=index)
    make_nonprivate(old.copy)
    assert old.store(old.b).ensure() == old.active
    assert {row["key_id"] for row in saved_signing(old.root)} == set(others)
    harden_private_path(old.copy, mode=0o600)
    assert old.store(old.b).ensure() == old.active
    assert {row["key_id"] for row in saved_signing(old.root)} == set(others[:3])


@pytest.fixture
def encrypted(home):
    def store(reading=home.a):
        return encryption.Store(state_dir=home.root, kind="user", subject="test-sub",
                                device_uid="test-device", identity=reading)

    home.encryption = store
    home.recipient = store().ensure()
    row, = encryption_rows(home.root)
    home.encryption_row = row
    forget_database(home.root)
    path = home.root / "identity" / "encryption-keys" / row["locator"] / "key.json"
    path.parent.mkdir(mode=0o700, parents=True)
    path.parent.parent.chmod(0o700)
    write_private_file_atomic(path, json.dumps({
        "schemaVersion": 1, "algorithm": "X25519", "keyKind": "user", "subject": "test-sub",
        "deviceUid": "test-device", "machineFingerprint": row["machine_fingerprint"], "keyId": row["key_id"],
        "publicKey": row["public_key"], "privateKey": row["private_key"], "createdAt": row["created_at"],
        "state": "local"}).encode(), create_parent=False)
    home.encryption_file = path
    return home


@pytest.mark.parametrize("call", ["ensure", "status", "recipient"])
def test_the_encryption_key_moves_on_first_use(encrypted, call):
    getattr(encrypted.encryption(), call)()
    assert hidden(encryption_rows(encrypted.root)) == hidden([encrypted.encryption_row])
    assert not encrypted.encryption_file.exists()
    assert encrypted.encryption().ensure() == encrypted.recipient


def test_an_encryption_key_that_could_not_be_written_stays_in_its_file(encrypted, monkeypatch):
    before = hidden(encrypted.encryption_file.read_bytes())
    write = encryption.Store._write

    def altered(self, connection, record):
        write(self, connection, record)
        raise sqlite3.OperationalError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(encryption.Store, "_write", altered)
        encrypted.refused(encrypted.encryption().ensure)
    assert hidden(encrypted.encryption_file.read_bytes()) == before and not encryption_rows(encrypted.root)
    assert encrypted.encryption().ensure() == encrypted.recipient


def test_an_encryption_key_that_reads_back_differently_keeps_its_file(encrypted, monkeypatch):
    before = hidden(encrypted.encryption_file.read_bytes())
    write = encryption.Store._write

    def altered(self, connection, record):
        write(self, connection, record)
        connection.execute("UPDATE encryption_keys SET created_at = 'altered'")

    with monkeypatch.context() as patch:
        patch.setattr(encryption.Store, "_write", altered)
        encrypted.refused(encrypted.encryption().ensure)
    assert encryption_rows(encrypted.root)
    assert hidden(encrypted.encryption_file.read_bytes()) == before
    encrypted.refused(encrypted.encryption().ensure)
    assert hidden(encrypted.encryption_file.read_bytes()) == before


def run_an_earlier_version(encrypted):
    """The key moved already; an earlier version finds no file and makes its own key."""
    path = encrypted.encryption_file
    elsewhere = encryption.Store(state_dir=encrypted.root.parent / "later", kind="user", subject="test-sub",
                                 device_uid="test-device", identity=encrypted.a)
    later = elsewhere.ensure()
    row, = encryption_rows(encrypted.root.parent / "later")
    write_private_file_atomic(path, json.dumps({
        "schemaVersion": 1, "algorithm": "X25519", "keyKind": "user", "subject": "test-sub",
        "deviceUid": "test-device", "machineFingerprint": row["machine_fingerprint"], "keyId": row["key_id"],
        "publicKey": row["public_key"], "privateKey": row["private_key"], "createdAt": row["created_at"],
        "state": "local"}).encode(), create_parent=False)
    return later


def test_an_encryption_key_made_by_an_earlier_version_later_still_decrypts(encrypted):
    keys = encrypted.encryption()
    assert keys.ensure() == encrypted.recipient
    later = run_an_earlier_version(encrypted)
    assert keys.ensure() == encrypted.recipient
    assert not encrypted.encryption_file.exists()
    peer = encryption.Store(state_dir=encrypted.root.parent / "peer", kind="user", subject="peer",
                            device_uid="peer-device", identity=encrypted.a)
    public = peer.ensure()
    for mine in (encrypted.recipient, later):
        shared = keys.exchange(public["publicKey"], key_id=mine["keyId"])
        assert hidden(shared) == hidden(peer.exchange(mine["publicKey"], key_id=public["keyId"]))
    assert encrypted.encryption(encrypted.b).status()["state"] == "quarantined"
    encrypted.refused(lambda: encrypted.encryption(encrypted.b).exchange(public["publicKey"], key_id=later["keyId"]))
    assert keys.ensure() == encrypted.recipient
    keys.exchange(public["publicKey"], key_id=later["keyId"])
    keys.revoke()
    assert not any(row["private_key"] for row in encryption_rows(encrypted.root))


def test_only_the_encryption_key_published_before_the_move_is_published_afterwards(encrypted):
    """Others seal to the published key, so a second key must never take its place."""
    keys = encrypted.encryption()
    keys.ensure()
    later = run_an_earlier_version(encrypted)
    for _ in range(3):
        assert encrypted.encryption().ensure() == encrypted.recipient
        assert encrypted.encryption().status() == encrypted.recipient
        assert encrypted.encryption().recipient().key_id == encrypted.recipient["keyId"]
    encrypted.encryption(encrypted.b).status()
    assert keys.ensure() == encrypted.recipient
    rows = {row["key_id"]: row["is_current"] for row in encryption_rows(encrypted.root)}
    assert rows == {encrypted.recipient["keyId"]: 1, later["keyId"]: 0}


def test_an_encryption_key_file_another_process_just_moved_is_not_a_fault(encrypted, monkeypatch):
    read = encryption.read_private_file

    def moved_meanwhile(path, **kwargs):
        monkeypatch.setattr(encryption, "read_private_file", read)
        encrypted.encryption().ensure()
        return read(path, **kwargs)

    monkeypatch.setattr(encryption, "read_private_file", moved_meanwhile)
    assert encrypted.encryption().ensure() == encrypted.recipient


@pytest.mark.parametrize("at", ["current", "copy"])
def test_signing_key_files_another_process_just_moved_are_not_a_fault(old, monkeypatch, at):
    read = legacy.read_private_file
    target = old.files.current if at == "current" else old.copy

    def moved_meanwhile(path, **kwargs):
        if path == target:
            monkeypatch.setattr(legacy, "read_private_file", read)
            old.store(old.b).ensure()
        return read(path, **kwargs)

    monkeypatch.setattr(legacy, "read_private_file", moved_meanwhile)
    assert old.store().ensure() == old.original


def test_a_retirement_that_could_not_be_read_at_first_counts_once_it_can(old):
    old.files.write_archive(old.saved, state="retired")
    make_nonprivate(old.archive)
    assert old.store().ensure() == old.original
    assert old.archive.exists()
    harden_private_path(old.archive, mode=0o600)
    assert old.store().ensure()["keyId"] != old.original["keyId"]
    assert revoked_signing(old.root) == {old.original["keyId"]}
    assert not old.archive.exists()


@pytest.mark.parametrize("fault", ["damaged", "not-private"])
def test_an_unreadable_encryption_key_file_is_reported_and_not_replaced(encrypted, fault):
    path = encrypted.encryption_file
    if fault == "damaged":
        path.write_text("{")
    else:
        make_nonprivate(path)
    before = hidden(path.read_bytes())
    encrypted.refused(encrypted.encryption().ensure)
    assert hidden(path.read_bytes()) == before and not database(encrypted.root).exists()


def test_moving_changes_nothing_a_second_time(old):
    old.store(old.b).ensure()
    before = snapshot(old.root)
    old.store(old.b).ensure()
    assert snapshot(old.root) == before
