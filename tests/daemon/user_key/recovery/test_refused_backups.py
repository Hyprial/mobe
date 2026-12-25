"""A recovery copy that may not be read is kept and named as such; it is not a damaged one (#1732).

Access that is too wide says nothing about the content, so deleting such a copy can
destroy the only private key. It is also never restored while access stays wide.
A revoked key is the one exception: its copy goes, whatever its access.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.user.user_key import store as signing
from mobe.kernel import MachineIdentity, harden_private_path, ipc_errors
from tests.support.windows_suite.private_paths import make_nonprivate

A = MachineIdentity("known", "test", "test-machine-a")
B = MachineIdentity("known", "test", "test-machine-b")


def store(root, reading=A):
    return signing.Store(state_dir=root, owner="alice@test.invalid", subject="test-sub",
                         device_uid="test-device", identity=reading)


@pytest.fixture
def switched(tmp_path):
    """The product itself saved A's key when the home moved to machine B."""
    original = store(tmp_path).ensure()
    current = store(tmp_path, B).ensure()
    saved, = (store(tmp_path).root / "quarantine" / "recovery").iterdir()
    assert json.loads(saved.read_text())["keyId"] == original["keyId"]
    return original, current, saved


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
    before = saved.read_bytes()
    make_nonprivate(saved)
    refused(lambda: store(tmp_path).ensure(existing_only=existing_only))
    assert saved.read_bytes() == before
    harden_private_path(saved, mode=0o600)
    assert store(tmp_path).ensure(existing_only=existing_only) == original


@pytest.mark.parametrize("existing_only", [True, False], ids=["offline", "login"])
def test_without_a_current_key_nothing_is_restored_removed_or_created(tmp_path, switched, existing_only):
    original, _, saved = switched
    keys = store(tmp_path)
    (keys.root / "key.json").unlink()
    before = saved.read_bytes()
    make_nonprivate(saved)
    refused(lambda: keys.ensure(existing_only=existing_only))
    refused(keys.ensure_absent_only)
    assert not (keys.root / "key.json").exists()
    assert saved.read_bytes() == before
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
    assert private not in caplog.text and saved.name not in caplog.text


def test_a_refused_copy_with_a_second_name_is_still_removed(tmp_path, switched):
    _, current, saved = switched
    other = tmp_path / "second-name"
    other.hardlink_to(saved)
    make_nonprivate(saved)
    assert store(tmp_path, B).ensure() == current
    assert other.exists() and not saved.exists()


def test_a_revoked_copy_goes_even_when_it_may_not_be_read(tmp_path, switched):
    original, _, saved = switched
    make_nonprivate(saved)
    store(tmp_path, B).apply_revocations(frozenset({original["keyId"]}))
    assert not saved.exists()
    replacement = store(tmp_path).ensure()
    assert replacement["keyId"] != original["keyId"]


def test_a_revoked_copy_that_cannot_be_removed_reports_failure_until_it_is_gone(
    tmp_path, switched, monkeypatch
):
    original, _, saved = switched
    revoked = frozenset({original["keyId"]})
    make_nonprivate(saved)
    unlink = Path.unlink

    def fail(path, *args, **kwargs):
        if path == saved:
            raise PermissionError("injected")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        refused(lambda: store(tmp_path, B).apply_revocations(revoked))
        assert saved.exists()
    harden_private_path(saved, mode=0o600)
    store(tmp_path, B).apply_revocations(revoked)
    assert not saved.exists()
    assert store(tmp_path).ensure()["keyId"] != original["keyId"]


def test_a_revoked_copy_open_in_another_reader_is_retried(tmp_path, switched):
    """Windows refuses to replace or delete an open file; POSIX allows both."""
    original, _, saved = switched
    revoked = frozenset({original["keyId"]})
    with saved.open("rb"):
        if os.name == "nt":
            refused(lambda: store(tmp_path, B).apply_revocations(revoked))
            assert saved.exists()
    store(tmp_path, B).apply_revocations(revoked)
    assert not saved.exists()


def test_a_revoked_current_key_is_replaced_although_its_copy_may_not_be_read(tmp_path):
    keys = store(tmp_path)
    original = keys.ensure()
    store(tmp_path, B).ensure()
    saved, = (keys.root / "quarantine" / "recovery").iterdir()
    assert keys.ensure() == original
    record = json.loads((keys.root / "key.json").read_text())
    signing._write_key_record(saved, {**record, "state": "quarantined"})
    make_nonprivate(saved)
    replacement = keys.ensure(revoked_key_ids=frozenset({original["keyId"]}))
    assert replacement["keyId"] != original["keyId"]
    assert not saved.exists()
