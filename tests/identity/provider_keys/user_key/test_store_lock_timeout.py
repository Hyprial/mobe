"""A caller can bound how long the signing key store waits for its own file lock.

The default wait is unchanged (15 s).  A caller on a periodic maintenance path
passes a short one so a lock held elsewhere cannot stall that path.

Keys and the audit log are locked separately: an operation on a key waits for
the key database, ``locked()`` waits for the audit log's file lock.  SQLite
counts its wait in whole milliseconds, so that lower bound is 10 ms short.
"""

from __future__ import annotations

import os
import time

import pytest

import mobe.identity as identity
from mobe.kernel import (
    harden_private_path,
    MachineIdentity,
    PrivateAccessUnsupported,
    ProcessFileLock,
)
from mobe.core.domain.cells.kinds.user.user_key import store as store_module
from mobe.core.domain.cells.kinds.user.user_key.storage import database as database_module
from mobe.kernel.impl.manysys.fs import private_access
from tests.support.user_keys import database, held


def _signing_store(tmp_path):
    return identity.UserKey.Store(
        state_dir=tmp_path / "state",
        owner="alice@example",
        subject="subject-alice",
        device_uid="device-a",
        identity=MachineIdentity("known", "test", "machine-a"),
    )


def test_the_default_lock_wait_is_unchanged_and_the_short_wait_gives_up_at_the_timeout(
    tmp_path,
) -> None:
    store = _signing_store(tmp_path)
    first = store.ensure()
    with store.locked():
        pass
    audit_lock = ProcessFileLock(store.root / ".lock")
    audit_lock.acquire(0.0)
    try:
        with held(tmp_path / "state"):
            started = time.perf_counter()
            with pytest.raises(identity.UserKey.Error) as refused:
                store.ensure(lock_timeout=0.3)
            elapsed = time.perf_counter() - started
        start_locked = time.perf_counter()
        with pytest.raises(identity.UserKey.Error) as refused_by_locked:
            with store.locked(timeout=0.3):
                raise AssertionError("the lock was taken")
        locked_elapsed = time.perf_counter() - start_locked
    finally:
        audit_lock.release()

    assert refused.value.code == "USER_KEY_QUARANTINED"
    assert 0.29 <= elapsed < 3.0
    assert refused_by_locked.value.code == "USER_KEY_QUARANTINED"
    assert 0.3 <= locked_elapsed < 3.0
    assert store.ensure() == first


def test_new_lock_is_private_before_acquisition_and_reused(tmp_path, monkeypatch) -> None:
    store = _signing_store(tmp_path)
    path = store.root / ".lock"
    validated = []
    inspect = private_access.inspect_private_file

    def check_before_acquire(target):
        metadata = inspect(target)
        if target == path:
            assert ProcessFileLock(target).probe() == "free"
            validated.append(metadata)
        return metadata

    monkeypatch.setattr(private_access, "inspect_private_file", check_before_acquire)
    with store.locked(timeout=0.0):
        assert ProcessFileLock(path).probe() == "self-owned"
    with store.locked(timeout=0.0):
        assert len(validated) == 2
        assert os.path.samestat(*validated)
    assert ProcessFileLock(path).probe() == "free"


def test_lock_is_released_if_post_acquire_validation_fails(tmp_path, monkeypatch) -> None:
    store = _signing_store(tmp_path)
    path = store.root / ".lock"
    observed = ProcessFileLock(path)
    inspect = store_module.inspect_private_file
    refusals = []

    def refuse_while_held(target):
        if target == path and observed.probe() == "self-owned":
            refusals.append(target)
            raise PrivateAccessUnsupported("unsafe-acl")
        return inspect(target)

    monkeypatch.setattr(store_module, "inspect_private_file", refuse_while_held)
    with pytest.raises(identity.UserKey.Error) as refused:
        with store.locked(timeout=0.0):
            pytest.fail("the rejected lock was yielded")

    assert refused.value.code == "USER_KEY_QUARANTINED"
    assert refusals == [path]
    assert observed.probe() == "free"


def test_generated_key_is_hardened_before_publication(tmp_path, monkeypatch) -> None:
    store = _signing_store(tmp_path)
    path = database(tmp_path / "state")
    hardened = []
    violation = database_module.private_metadata_violation

    def harden(target, *, mode):
        harden_private_path(target, mode=mode)
        if target.parent == path.parent and target.name.startswith(".keys.sqlite."):
            hardened.append(target)

    def violation_needing_account_grant(target, metadata, *, mode):
        if target == path and not hardened:
            return "unsafe-acl"
        return violation(target, metadata, mode=mode)

    monkeypatch.setattr(private_access, "harden_private_path", harden)
    monkeypatch.setattr(database_module, "private_metadata_violation", violation_needing_account_grant)
    first = store.ensure()

    assert store.ensure() == first
    assert len(hardened) == 1
