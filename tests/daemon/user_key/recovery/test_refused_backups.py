"""A recovery copy of an earlier version that may not be read is kept and named as such (#1732).

Access that is too wide says nothing about the content, so deleting such a copy can
destroy the only private key. It is also never restored while access stays wide.
A copy named after a revoked key stays as well, but holds up no replacement.
"""

from __future__ import annotations

import json
import os

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.kernel import MachineIdentity, harden_private_path, ipc_errors
from tests.support.user_keys import OldFiles, current_signing, forget_database, hidden, signing_rows
from tests.support.windows_suite.private_paths import make_nonprivate

A = MachineIdentity("known", "test", "test-machine-a")
B = MachineIdentity("known", "test", "test-machine-b")


def store(root, reading=A):
    return signing.Store(state_dir=root, owner="alice@test.invalid", subject="test-sub",
                         device_uid="test-device", identity=reading)


@pytest.fixture
def switched(tmp_path):
    """The home moved from machine A to B under a version that kept keys as files."""
    original = store(tmp_path).ensure()
    current = store(tmp_path, B).ensure()
    rows = {row["key_id"]: row for row in signing_rows(tmp_path)}
    forget_database(tmp_path)
    files = OldFiles(tmp_path, "alice@test.invalid")
    files.write_current(rows[current["keyId"]])
    return original, current, files.write_copy(rows[original["keyId"]])


def refused(call):
    with pytest.raises(signing.Error) as caught:
        call()
    assert caught.value.code == ipc_errors.USER_KEY_QUARANTINED


def test_the_copy_the_product_made_restores_the_same_key(tmp_path, switched):
    original, _, _ = switched
    assert store(tmp_path).ensure() == original


@pytest.mark.parametrize("existing_only", [True, False], ids=["offline", "login"])
def test_the_only_copy_is_kept_refused_and_restored_once_access_is_private(tmp_path, switched, existing_only):
    original, _, saved = switched
    before = hidden(saved.read_bytes())
    make_nonprivate(saved)
    refused(lambda: store(tmp_path).ensure(existing_only=existing_only))
    as_expected = bool(hidden(saved.read_bytes()) == before)
    assert as_expected
    harden_private_path(saved, mode=0o600)
    assert store(tmp_path).ensure(existing_only=existing_only) == original


@pytest.mark.parametrize("existing_only", [True, False], ids=["offline", "login"])
def test_without_a_current_key_nothing_is_restored_removed_or_created(tmp_path, switched, existing_only):
    original, _, saved = switched
    keys = store(tmp_path)
    (keys.root / "key.json").unlink()
    before = hidden(saved.read_bytes())
    make_nonprivate(saved)
    refused(lambda: keys.ensure(existing_only=existing_only))
    refused(keys.ensure_absent_only)
    as_expected = bool(current_signing(tmp_path) is None)
    assert as_expected
    as_expected = bool(hidden(saved.read_bytes()) == before)
    assert as_expected
    harden_private_path(saved, mode=0o600)
    assert keys.ensure(existing_only=existing_only) == original


def test_a_usable_key_keeps_working_and_the_log_says_why_the_copy_stays(tmp_path, switched, caplog):
    _, current, saved = switched
    private = json.loads(saved.read_text())["privateKey"]
    make_nonprivate(saved)
    assert store(tmp_path, B).ensure() == current
    assert saved.exists()
    assert "access is not private; in the quarantine/recovery directory" in caplog.text
    assert str(tmp_path) not in caplog.text
    leaked = private in caplog.text
    assert not leaked and saved.name not in caplog.text


def test_a_refused_copy_with_a_second_name_is_kept_and_does_not_block(tmp_path, switched):
    original, current, saved = switched
    other = tmp_path / "second-name"
    other.hardlink_to(saved)
    make_nonprivate(saved)
    assert store(tmp_path, B).ensure() == current
    replacement = store(tmp_path).ensure()
    assert replacement["keyId"] not in {original["keyId"], current["keyId"]}
    assert other.exists() and saved.exists()


def test_a_revoked_copy_that_may_not_be_read_stays_and_does_not_block(tmp_path, switched):
    original, _, saved = switched
    make_nonprivate(saved)
    store(tmp_path, B).apply_revocations(frozenset({original["keyId"]}))
    replacement = store(tmp_path).ensure()
    assert replacement["keyId"] != original["keyId"]
    assert saved.exists()
    harden_private_path(saved, mode=0o600)
    assert store(tmp_path).ensure() == replacement
    assert not saved.exists()


def test_a_revoked_copy_open_in_another_reader_goes_later(tmp_path, switched):
    """Windows refuses to delete an open file; POSIX allows it."""
    original, _, saved = switched
    revoked = frozenset({original["keyId"]})
    with saved.open("rb"):
        store(tmp_path, B).apply_revocations(revoked)
        assert saved.exists() == (os.name == "nt")
    store(tmp_path, B).ensure(revoked_key_ids=revoked)
    assert not saved.exists()


def test_a_revoked_current_key_is_replaced_although_its_copy_may_not_be_read(tmp_path, switched):
    original, _, saved = switched
    files = OldFiles(tmp_path, "alice@test.invalid")
    row = json.loads(saved.read_text())
    files.current.write_text(json.dumps({**row, "state": "unbound"}))
    make_nonprivate(saved)
    replacement = store(tmp_path).ensure(revoked_key_ids=frozenset({original["keyId"]}))
    assert replacement["keyId"] != original["keyId"]
    assert saved.exists()
