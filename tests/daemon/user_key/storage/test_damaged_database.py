"""A key database that cannot be used is kept and reported; it never means "no key yet" (#1732)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.core.domain.cells.kinds.user.user_key.storage import KeyDatabase, LegacySigningFiles
from mobe.kernel import harden_private_path, write_private_file_atomic
from tests.support.user_keys import (
    change_signing, connected, database, day, held, hidden, OldFiles, revoked_signing, snapshot,
)
from tests.support.windows_suite.private_paths import make_nonprivate


def damage(path, kind):
    good = path.read_bytes()
    if kind == "other-database":
        path.unlink()
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE something (else_ TEXT)")
    elif kind == "newer-version":
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA user_version = 99")
    elif kind == "missing-table":
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("DROP TABLE revoked_signing_keys")
    elif kind == "wal-mode":
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
    else:
        path.write_bytes({"empty": b"", "one-page": good[:4096], "torn-page": good[:5000],
                          "junk": b"not a database " * 600}[kind])
    path.chmod(0o600)
    return hidden(path.read_bytes())


OPERATIONS = {
    "login": lambda keys: keys.ensure(),
    "offline": lambda keys: keys.ensure(existing_only=True),
    "no-snapshot": lambda keys: keys.ensure(revoked_key_ids=None),
    "first-key": lambda keys: keys.ensure_absent_only(),
    "sign": lambda keys: keys.load_for_signing(),
    "status": lambda keys: keys.status(),
    "presence": lambda keys: keys.presence(),
    "revoke": lambda keys: keys.apply_revocations(frozenset({"ed25519:" + "0" * 32})),
}


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("kind", ["empty", "one-page", "torn-page", "junk", "other-database", "newer-version",
                                  "missing-table", "wal-mode"])
def test_an_unusable_database_is_reported_and_left_as_it_is(home, kind, operation):
    keys = home.store()
    keys.ensure()
    path = database(home.root)
    before = damage(path, kind)
    home.refused(lambda: OPERATIONS[operation](keys))
    as_expected = bool(hidden(path.read_bytes()) == before)
    assert as_expected


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_database_others_may_read_is_refused_and_works_again_once_private(home, operation):
    keys = home.store()
    original = keys.ensure()
    path = database(home.root)
    before = hidden(path.read_bytes())
    make_nonprivate(path)
    home.refused(lambda: OPERATIONS[operation](keys))
    as_expected = bool(hidden(path.read_bytes()) == before)
    assert as_expected
    harden_private_path(path, mode=0o600)
    assert keys.ensure() == original


def test_a_link_in_place_of_the_database_is_refused(home, tmp_path):
    keys = home.store()
    keys.ensure()
    path = database(home.root)
    elsewhere = tmp_path / "elsewhere.sqlite"
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    home.refused(keys.ensure)
    assert path.is_symlink()


def test_a_busy_database_is_told_apart(home):
    keys = home.store()
    keys.ensure()
    before = snapshot(home.root)
    with held(home.root):
        for call in (keys.load_for_signing, keys.ensure, keys.ensure_absent_only, keys.presence):
            with pytest.raises(signing.Busy):
                call(lock_timeout=0.05)
    assert snapshot(home.root) == before


def test_asking_creates_nothing(home):
    keys = home.store()
    assert keys.presence() == "never"
    assert keys.status()["state"] == "absent"
    assert keys.current_revocation_pending(frozenset({"ed25519:" + "0" * 32})) is False
    with pytest.raises(signing.Error):
        keys.load_for_signing()
    with pytest.raises(signing.Error):
        keys.ensure(existing_only=True)
    assert not home.root.exists()


def test_a_record_that_contradicts_itself_is_reported_before_anything_is_cleaned_up(home):
    saved = home.store().ensure()
    current = home.store(home.b).ensure()
    change_signing(home.root, saved["keyId"], set_aside_on=day(31).isoformat())
    change_signing(home.root, current["keyId"], public_key="damaged")
    before = snapshot(home.root)
    home.refused(home.store(home.b).ensure)
    home.refused(lambda: home.store(home.b).ensure(existing_only=True))
    assert snapshot(home.root) == before


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_a_file_beside_the_database_that_may_expose_keys_is_refused(home, suffix):
    keys = home.store()
    original = keys.ensure()
    path = database(home.root)
    beside = path.with_name(path.name + suffix)
    beside.write_bytes(b"left behind")
    make_nonprivate(beside)
    before = hidden(path.read_bytes())
    home.refused(keys.ensure)
    as_expected = bool(hidden(path.read_bytes()) == before and beside.read_bytes() == b"left behind")
    assert as_expected
    beside.unlink()
    assert keys.ensure() == original


def test_a_journal_another_process_creates_during_the_check_is_not_a_fault(home, monkeypatch):
    """Every write of another process makes a journal appear and go again."""
    keys = home.store()
    original = keys.ensure()
    path = database(home.root)
    write_private_file_atomic(path.with_name(path.name + "-journal"), b"", create_parent=False)
    lstat = Path.lstat

    def not_there_yet(target):
        if target.name.endswith("-journal"):
            raise FileNotFoundError(target.name)
        return lstat(target)

    monkeypatch.setattr(Path, "lstat", not_there_yet)
    assert keys.ensure() == original


def test_a_journal_without_its_database_is_not_a_new_home(home):
    keys = home.store()
    keys.ensure()
    path = database(home.root)
    journal = path.with_name(path.name + "-journal")
    path.rename(journal)
    for call in (keys.ensure, keys.presence, keys.status, keys.ensure_absent_only,
                 lambda: keys.ensure(existing_only=True)):
        home.refused(call)
    assert journal.exists() and not path.exists()


def test_statistics_sqlite_keeps_for_itself_do_not_count_as_damage(home):
    keys = home.store()
    original = keys.ensure()
    with connected(home.root) as connection:
        connection.execute("ANALYZE")
        assert connection.execute("SELECT count(*) FROM sqlite_stat1").fetchone()[0]
    assert keys.ensure() == original


def test_a_database_that_cannot_be_built_is_reported_like_any_other_fault(home, monkeypatch):
    def fail(_self):
        raise sqlite3.OperationalError("injected")

    with monkeypatch.context() as patch:
        patch.setattr(KeyDatabase, "_publish", fail)
        home.refused(home.store().ensure)
    assert home.store().ensure()["state"] == "unbound"


def test_a_key_moved_while_asking_still_counts_as_present(old, monkeypatch):
    has_current = LegacySigningFiles.has_current

    def moved_meanwhile(files):
        monkeypatch.setattr(LegacySigningFiles, "has_current", has_current)
        old.store(old.b).ensure()
        return has_current(files)

    monkeypatch.setattr(LegacySigningFiles, "has_current", moved_meanwhile)
    assert old.store().presence() == "present"


def test_a_revocation_is_recorded_on_a_device_without_any_key(home):
    keys = home.store()
    keys.apply_revocations(frozenset({"ed25519:" + "0" * 32}))
    assert revoked_signing(home.root) == {"ed25519:" + "0" * 32}
    assert keys.presence() == "never"
    assert keys.ensure_absent_only()["state"] == "unbound"


@pytest.mark.parametrize("state", ["unbound", "quarantined", "retired"])
def test_any_record_counts_as_present(home, state):
    keys = home.store()
    original = keys.ensure()
    if state == "quarantined":
        assert home.store(home.b).status()["state"] == state
    if state == "retired":
        keys.apply_revocations(frozenset({original["keyId"]}))
    before = snapshot(home.root)
    assert keys.presence() == "present"
    assert snapshot(home.root) == before


@pytest.mark.parametrize("trace", ["current", "copy", "archive", "damaged-archive"])
def test_a_trace_of_an_earlier_version_counts_as_present(home, old, trace):
    fresh = home.root.parent / "other"
    files = OldFiles(fresh, "alice@test.invalid")
    if trace == "current":
        path = files.write_current(old.current)
    elif trace == "copy":
        path = files.write_copy(old.saved)
    else:
        path = files.write_archive(old.saved)
    if trace == "damaged-archive":
        path.write_text("{")
    keys = signing.Store(state_dir=fresh, owner="alice@test.invalid", subject="test-sub",
                         device_uid="test-device", identity=home.a)
    before = hidden(path.read_bytes())
    assert keys.presence() == "present"
    as_expected = bool(hidden(path.read_bytes()) == before and not database(fresh).exists())
    assert as_expected
    if trace != "current":
        home.refused(keys.ensure_absent_only)
        assert path.exists() and not database(fresh).exists()


@pytest.mark.parametrize("fault", ["damaged", "not-private"])
def test_an_unreadable_key_file_is_neither_present_nor_never(home, old, fault):
    if fault == "damaged":
        old.files.current.write_text("{")
    else:
        make_nonprivate(old.files.current)
    before = hidden(old.files.current.read_bytes())
    for call in (home.store().presence, home.store().ensure, home.store().ensure_absent_only):
        home.refused(call)
    as_expected = bool(hidden(old.files.current.read_bytes()) == before)
    assert as_expected
    assert not database(home.root).exists()
