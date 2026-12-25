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
    current_signing, database, day, encryption_rows, forget_database, saved_signing, signing_rows, snapshot,
)
from tests.support.windows_suite.private_paths import make_nonprivate


class Interrupted(BaseException):
    """Stands for the process ending at this point."""


def contents(files):
    return {path: path.read_bytes() for path in files.root.rglob("*") if path.is_file()}


def test_a_home_of_an_earlier_version_keeps_every_key(old):
    assert old.store(old.b).ensure() == old.active
    assert not old.files.current.exists() and not old.files.quarantine.exists()
    assert current_signing(old.root)["key_id"] == old.active["keyId"]
    saved, = saved_signing(old.root)
    assert (saved["key_id"], saved["private_key"]) == (old.saved["key_id"], old.saved["private_key"])
    assert saved["set_aside_on"] == day(4).isoformat()
    assert old.store().ensure() == old.original


@pytest.mark.parametrize("call", ["load_for_signing", "status", "ensure_absent_only"])
def test_any_first_use_moves_the_current_key(old, call):
    getattr(old.store(old.b), call)()
    assert not old.files.current.exists()
    assert current_signing(old.root)["private_key"] == old.current["private_key"]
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
        expected = adopt(self, found, today)
        self._connection.execute("UPDATE signing_keys SET created_at = 'altered'")
        return expected

    with monkeypatch.context() as patch:
        patch.setattr(SigningRows, "adopt", altered)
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
    assert old.current["private_key"] not in caplog.text and str(old.root) not in caplog.text
    assert old.store(old.b).ensure() == old.active
    assert not old.files.current.exists()


def test_a_key_made_by_an_earlier_version_later_does_not_replace_the_database(old):
    keys = old.store(old.b)
    assert keys.ensure() == old.active
    before = current_signing(old.root)
    elsewhere = old.root.parent / "later"
    Store(state_dir=elsewhere, owner=old.current["owner"], subject="test-sub",
          device_uid="test-device", identity=old.b).ensure()
    later, = signing_rows(elsewhere)
    old.files.write_current(later)
    assert keys.ensure() == old.active
    assert current_signing(old.root) == before
    assert not old.files.current.exists()
    assert later["private_key"] in {row["private_key"] for row in saved_signing(old.root)}


@pytest.mark.parametrize("kind", ["owner", "name", "pair", "symlink", "hardlink", "date", "damaged"])
def test_an_invalid_copy_is_not_moved_and_is_removed(old, tmp_path, kind):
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
    assert old.store().ensure() != old.original
    assert not saved.exists() and not saved.is_symlink()
    assert old.saved["private_key"] not in {row["private_key"] for row in signing_rows(old.root)}
    if kind in {"symlink", "hardlink"}:
        assert json.loads(alternate.read_text())["privateKey"] == old.saved["private_key"]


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
def test_a_copy_that_cannot_be_read_yet_stops_a_replacement_and_moves_later(old, monkeypatch, fault):
    keys = old.store()
    before = old.copy.read_bytes()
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
    assert old.copy.read_bytes() == before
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
    assert encryption_rows(encrypted.root) == [encrypted.encryption_row]
    assert not encrypted.encryption_file.exists()
    assert encrypted.encryption().ensure() == encrypted.recipient


def test_an_encryption_key_file_is_kept_until_it_was_read_back(encrypted, monkeypatch):
    before = encrypted.encryption_file.read_bytes()
    write = encryption.Store._write

    def altered(self, connection, record):
        write(self, connection, record)
        raise sqlite3.OperationalError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(encryption.Store, "_write", altered)
        encrypted.refused(encrypted.encryption().ensure)
    assert encrypted.encryption_file.read_bytes() == before and encryption_rows(encrypted.root) == []
    assert encrypted.encryption().ensure() == encrypted.recipient


@pytest.mark.parametrize("fault", ["damaged", "not-private"])
def test_an_unreadable_encryption_key_file_is_reported_and_not_replaced(encrypted, fault):
    path = encrypted.encryption_file
    if fault == "damaged":
        path.write_text("{")
    else:
        make_nonprivate(path)
    before = path.read_bytes()
    encrypted.refused(encrypted.encryption().ensure)
    assert path.read_bytes() == before and not database(encrypted.root).exists()


def test_moving_changes_nothing_a_second_time(old):
    old.store(old.b).ensure()
    before = snapshot(old.root)
    old.store(old.b).ensure()
    assert snapshot(old.root) == before
