"""A revoked key cannot come back, from the database or from an older file (#1732)."""

from __future__ import annotations

import sqlite3
from os.path import samestat
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.user.user_key.crypto import generate
from mobe.kernel import harden_private_path
from tests.support.user_keys import (
    change_signing,
    connected,
    database,
    day,
    hidden,
    revoked_signing,
    signing_rows,
)
from tests.support.windows_suite.private_paths import make_nonprivate


def no_trace(home, private, *, hard_link: Path | None = None):
    files = [path for path in database(home.root).parent.iterdir() if path.is_file()]
    assert files == [database(home.root)]
    if hard_link is not None:
        files.append(hard_link)
    marker = private.encode()
    remnants = tuple(marker in path.read_bytes() for path in files)
    assert not any(remnants), f"the private half is still on disk (database first): {remnants}"


def _padding_rows(start: int, stop: int):
    for index in range(start, stop):
        key_id, public, private = generate()
        yield (
            "page-padding@test.invalid", key_id, public, private,
            "test-padding-" + "x" * 600, f"padding-device-{index}",
        )


def _fill_signing_pages(connection: sqlite3.Connection) -> int:
    """Leave a free slot separated from the target cell by a live padding row."""
    connection.execute("PRAGMA secure_delete = ON")
    secure_delete = connection.execute("PRAGMA secure_delete").fetchone()[0]
    assert secure_delete == 1, "padding must use secure deletion"
    for start, stop in ((0, 129), (129, 257)):
        connection.executemany(
            "INSERT INTO signing_keys (owner, key_id, public_key, private_key, subject, device_uid, "
            "machine_fingerprint, created_at, state, is_current, set_aside_on) "
            "VALUES (?, ?, ?, ?, ?, ?, 'test-padding-machine', '2026-01-01', 'quarantined', 0, '2026-01-01')",
            _padding_rows(start, stop),
        )
    removed = connection.execute(
        "DELETE FROM signing_keys WHERE owner = ? AND device_uid = ?",
        ("page-padding@test.invalid", "padding-device-1"),
    )
    assert removed.rowcount == 1
    return secure_delete


def _signing_leaf_cells(connection: sqlite3.Connection) -> dict[int, int] | None:
    try:
        return dict(connection.execute(
            "SELECT pageno, ncell FROM dbstat WHERE name = 'signing_keys' AND pagetype = 'leaf'"
        ).fetchall())
    except sqlite3.OperationalError as error:
        if str(error) != "no such table: dbstat":
            raise
        return None


def test_revocation_erases_a_key_from_a_multi_page_database_and_its_hard_link(home, record_property):
    store = home.store()
    target_id = store.ensure()["keyId"]
    db_path = database(home.root)
    with connected(home.root) as connection:
        private = connection.execute(
            "SELECT private_key FROM signing_keys WHERE key_id = ?", (target_id,)
        ).fetchone()[0]
        has_private = isinstance(private, str) and bool(private)
        assert has_private, "the target must have a private half before filling"
        initial_pages = connection.execute("PRAGMA page_count").fetchone()[0]
        filling_mode = _fill_signing_pages(connection)
    with connected(home.root) as connection:
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        pages = connection.execute("PRAGMA page_count").fetchone()[0]
        subject_bytes = connection.execute("SELECT SUM(length(CAST(subject AS BLOB))) FROM signing_keys").fetchone()[0]
        signing_leaves = _signing_leaf_cells(connection)

    rows = signing_rows(home.root)
    row_count = len(rows)
    unique_key_count = len({row["key_id"] for row in rows})
    assert row_count == unique_key_count == 257
    target = next(row for row in rows if row["key_id"] == target_id)
    target_intact = target["private_key"] == private
    assert target_intact, "padding must preserve the target private half"
    sentinels = hidden([row for row in rows if row["key_id"] != target_id])
    raw = db_path.read_bytes()
    marker = private.encode()
    uniquely_visible = raw.count(marker) == 1
    assert uniquely_visible, "expected one on-disk copy of the target before revocation"
    page_index = raw.find(marker) // page_size
    if signing_leaves is None:
        assert pages - initial_pages >= 2 and subject_bytes > 2 * page_size
        page_start = page_index * page_size
        on_table_leaf = page_index > 0 and raw[page_start] == 0x0D
        assert on_table_leaf
        target_cells = int.from_bytes(raw[page_start + 3:page_start + 5], "big")
    else:
        assert len(signing_leaves) > 1
        target_cells = signing_leaves.get(page_index + 1, 0)
    assert target_cells > 1, "the target page must contain other live rows"
    record_property("signing_rows", row_count)
    record_property("signing_leaf_pages", len(signing_leaves) if signing_leaves is not None else "unavailable")
    record_property("target_leaf_cells", target_cells)
    record_property("page_size", page_size)
    record_property("database_pages_before_and_after_filling", f"{initial_pages}->{pages}")
    record_property("signing_subject_bytes", subject_bytes)
    record_property("filling_secure_delete", filling_mode)

    hard_link = home.root / "keys-hard-link.sqlite"
    original_file = db_path.stat()
    try:
        hard_link.hardlink_to(db_path)
    except OSError as error:
        pytest.fail(f"BLOCKED: test filesystem could not create a hard link (errno={error.errno})", pytrace=False)
    assert samestat(original_file, hard_link.stat()) and samestat(original_file, db_path.stat())
    record_property("same_file_before_revocation", True)

    store.apply_revocations(frozenset({target_id}))

    rows = signing_rows(home.root)
    target = next(row for row in rows if row["key_id"] == target_id)
    cleared = target["private_key"] is None
    retired = target["state"] == "retired" and target["set_aside_on"] is None
    revoked = revoked_signing(home.root) == {target_id}
    assert cleared and retired and revoked
    sentinels_intact = hidden([row for row in rows if row["key_id"] != target_id]) == sentinels
    assert sentinels_intact
    assert samestat(original_file, db_path.stat()) and samestat(original_file, hard_link.stat())
    record_property("revocation_committed", True)
    record_property("same_file_after_revocation", True)
    no_trace(home, private, hard_link=hard_link)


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
