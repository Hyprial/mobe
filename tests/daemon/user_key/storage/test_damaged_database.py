"""A key database that cannot be used is kept and reported; it never means "no key yet" (#1732)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.kernel import harden_private_path
from tests.support.user_keys import OldFiles, database, held, snapshot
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
    else:
        path.write_bytes({"empty": b"", "one-page": good[:4096], "torn-page": good[:5000],
                          "junk": b"not a database " * 600}[kind])
    path.chmod(0o600)
    return path.read_bytes()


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
@pytest.mark.parametrize("kind", ["empty", "one-page", "torn-page", "junk", "other-database", "newer-version"])
def test_an_unusable_database_is_reported_and_left_as_it_is(home, kind, operation):
    keys = home.store()
    keys.ensure()
    path = database(home.root)
    before = damage(path, kind)
    home.refused(lambda: OPERATIONS[operation](keys))
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_database_others_may_read_is_refused_and_works_again_once_private(home, operation):
    keys = home.store()
    original = keys.ensure()
    path = database(home.root)
    before = path.read_bytes()
    make_nonprivate(path)
    home.refused(lambda: OPERATIONS[operation](keys))
    assert path.read_bytes() == before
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
    keys.apply_revocations(frozenset({"ed25519:" + "0" * 32}))
    with pytest.raises(signing.Error):
        keys.load_for_signing()
    with pytest.raises(signing.Error):
        keys.ensure(existing_only=True)
    assert not home.root.exists()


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
    before = path.read_bytes()
    assert keys.presence() == "present"
    assert path.read_bytes() == before and not database(fresh).exists()
    if trace != "current":
        home.refused(keys.ensure_absent_only)
        assert path.exists() and not database(fresh).exists()


@pytest.mark.parametrize("fault", ["damaged", "not-private"])
def test_an_unreadable_key_file_is_neither_present_nor_never(home, old, fault):
    if fault == "damaged":
        old.files.current.write_text("{")
    else:
        make_nonprivate(old.files.current)
    before = old.files.current.read_bytes()
    for call in (home.store().presence, home.store().ensure, home.store().ensure_absent_only):
        home.refused(call)
    assert old.files.current.read_bytes() == before
    assert not database(home.root).exists()
