"""A revoked key cannot come back, from the database or from an older file (#1732)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.kernel import harden_private_path
from tests.support.user_keys import change_signing, database, day, revoked_signing, signing_rows
from tests.support.windows_suite.private_paths import make_nonprivate


def no_trace(home, private):
    files = [path for path in database(home.root).parent.iterdir() if path.is_file()]
    assert files == [database(home.root)]
    left = any(private.encode() in path.read_bytes() for path in files)
    assert not left, "the private half is still on disk"


@pytest.mark.parametrize("which", ["current", "saved"])
def test_a_revocation_clears_the_private_half_from_the_file(home, which):
    original = home.store().ensure()
    if which == "saved":
        home.store(home.b).ensure()
    private = next(row["private_key"] for row in signing_rows(home.root) if row["key_id"] == original["keyId"])
    home.store(home.b if which == "saved" else home.a).apply_revocations(frozenset({original["keyId"]}))
    no_trace(home, private)
    row = next(row for row in signing_rows(home.root) if row["key_id"] == original["keyId"])
    cleared = row["private_key"] is None
    assert cleared and (row["state"], row["set_aside_on"]) == ("retired", None)
    assert home.store().ensure()["keyId"] != original["keyId"]


def test_an_expired_key_is_cleared_from_the_file(home):
    original = home.store().ensure()
    private = signing_rows(home.root)[0]["private_key"]
    home.store(home.b).ensure()
    change_signing(home.root, original["keyId"], set_aside_on=day(31).isoformat())
    home.store(home.b).ensure()
    no_trace(home, private)
    as_expected = bool(original["keyId"] in {row["key_id"] for row in signing_rows(home.root)})
    assert as_expected


@pytest.mark.parametrize("existing_only", [True, False], ids=["offline", "login"])
def test_a_revoked_copy_that_could_not_be_removed_stays_blocked_once_readable(old, monkeypatch, existing_only):
    revoked = frozenset({old.original["keyId"]})
    make_nonprivate(old.copy)
    unlink = Path.unlink

    def fail(path, *args, **kwargs):
        if path == old.copy:
            raise PermissionError("injected")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        old.store(old.b).apply_revocations(revoked)
        assert old.copy.exists()
    harden_private_path(old.copy, mode=0o600)
    if existing_only:
        old.refused(lambda: old.store().ensure(existing_only=True))
    else:
        assert old.store().ensure()["keyId"] != old.original["keyId"]
    assert not old.copy.exists()
    no_trace(old, old.saved["private_key"])


def test_a_revoked_key_restored_as_a_file_is_not_moved_back(old):
    old.store(old.b).apply_revocations(frozenset({old.original["keyId"], old.active["keyId"]}))
    old.files.write_current(old.current)
    old.files.write_copy(old.saved)
    replacement = old.store().ensure()
    assert replacement["keyId"] not in {old.original["keyId"], old.active["keyId"]}
    assert not old.files.current.exists()
    no_trace(old, old.saved["private_key"])
    no_trace(old, old.current["private_key"])


def test_a_revocation_seen_before_any_key_blocks_a_copy_found_later(old):
    """The home was empty when the revocation came; an old backup is put back afterwards."""
    old.files.current.unlink()
    old.copy.unlink()
    old.archive.unlink()
    old.files.recovery.rmdir()
    old.files.quarantine.rmdir()
    old.store().apply_revocations(frozenset({old.original["keyId"]}))
    old.files.write_copy(old.saved)
    assert old.store().ensure()["keyId"] != old.original["keyId"]
    no_trace(old, old.saved["private_key"])


def test_a_key_an_earlier_version_retired_stays_retired(old):
    old.files.write_archive(old.saved, state="retired")
    assert old.store().ensure()["keyId"] != old.original["keyId"]
    no_trace(old, old.saved["private_key"])


def test_a_revocation_is_recorded_although_the_current_file_cannot_be_read(old):
    make_nonprivate(old.files.current)
    old.refused(lambda: old.store(old.b).apply_revocations(frozenset({old.active["keyId"]})))
    assert revoked_signing(old.root) == {old.active["keyId"]}
    harden_private_path(old.files.current, mode=0o600)
    assert old.store(old.b).ensure()["keyId"] != old.active["keyId"]
