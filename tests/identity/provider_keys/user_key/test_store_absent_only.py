"""A daemon start creates a signing key only for a home that never had one."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

from mobe import identity
from mobe.core.domain.cells.kinds.user.user_key import store as module
from mobe.kernel import MachineIdentity, ProcessFileLock, atomic_json_write

FIELDS = {"owner": "alice@example", "subject": "subject-alice", "device_uid": "device-a"}
MACHINE = ("known", "test", "machine-a")
PROGRAM = """
import json, pathlib, sys, time
from mobe import identity
from mobe.kernel import MachineIdentity
store = identity.UserKey.Store(state_dir=pathlib.Path(sys.argv[1]), **json.loads(sys.argv[2]),
                               identity=MachineIdentity(*json.loads(sys.argv[3])))
print("ready", flush=True)
sys.stdin.readline()
print(json.dumps(getattr(store, sys.argv[4])()), flush=True)
"""


def _digest(path):
    """Compare key files by digest only: a failing assertion never prints a record."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _same(path, before) -> bool:
    return _digest(path) == before


def _store(tmp_path, machine=MACHINE, **fields):
    return identity.UserKey.Store(state_dir=tmp_path / "state", **{**FIELDS, **fields},
                                  identity=MachineIdentity(*machine))


def test_an_absent_key_is_created_once(tmp_path):
    store = _store(tmp_path)
    created = store.ensure_absent_only()
    before = _digest(store.root / "key.json")
    assert created["state"] == "unbound" and created["publicKey"]
    assert store.ensure_absent_only() == created == store.ensure()
    assert _same(store.root / "key.json", before)


@pytest.mark.parametrize("state", ["unbound", "bound", "quarantined", "retired"])
def test_an_existing_record_is_returned_unchanged(tmp_path, state):
    store = _store(tmp_path)
    store.ensure()
    path = store.root / "key.json"
    atomic_json_write(path, {**json.loads(path.read_text()), "state": state})
    path.chmod(0o600)
    before = _digest(path)
    assert store.ensure_absent_only()["state"] == state
    assert _same(path, before) and not (store.root / "quarantine").exists()


@pytest.mark.parametrize("content", ["", "{", "{}"])
def test_an_unreadable_record_is_never_replaced(tmp_path, content):
    store = _store(tmp_path)
    store.ensure()
    path = store.root / "key.json"
    path.write_text(content)
    with pytest.raises(identity.UserKey.Error):
        store.ensure_absent_only()
    assert path.read_text() == content


def test_a_quarantined_copy_alone_also_prevents_a_new_key(tmp_path):
    store = _store(tmp_path)
    store.ensure()
    path = store.root / "key.json"
    atomic_json_write(path, {**json.loads(path.read_text()), "state": "retired"})
    path.chmod(0o600)
    store.ensure()
    path.unlink()
    with pytest.raises(identity.UserKey.Error) as refused:
        store.ensure_absent_only()
    assert refused.value.code == "USER_KEY_QUARANTINED" and not path.exists()


@pytest.mark.parametrize("other", ["ensure_absent_only", "ensure"])
def test_two_processes_leave_one_key(tmp_path, other):
    (tmp_path / "state").mkdir(mode=0o700)
    children = [
        subprocess.Popen(
            [sys.executable, "-c", PROGRAM, str(tmp_path / "state"), json.dumps(FIELDS), json.dumps(MACHINE),
             operation],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        for operation in ("ensure_absent_only", other)
    ]
    for child in children:
        assert child.stdout.readline() == "ready\n"
    for child in children:
        child.stdin.write("go\n")
        child.stdin.flush()
    answers = [json.loads(child.communicate(timeout=30)[0]) for child in children]
    assert answers[0] == answers[1] == _store(tmp_path).status()
    assert answers[0]["state"] == "unbound"


def test_a_held_lock_is_told_apart_from_a_quarantined_key(tmp_path):
    store = _store(tmp_path)
    store.ensure()
    held = ProcessFileLock(store.root / ".lock")
    held.acquire(0.0)
    try:
        for operation in (store.ensure_absent_only, store.load_for_signing):
            with pytest.raises(identity.UserKey.Busy) as busy:
                operation(lock_timeout=0.05)
            assert busy.value.code == "USER_KEY_QUARANTINED"
    finally:
        held.release()


def test_a_file_error_is_told_apart_from_a_quarantined_key(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.ensure()

    def fail(*_args, **_kwargs):
        raise OSError("disk")

    monkeypatch.setattr(module, "read_private_file", fail)
    with pytest.raises(identity.UserKey.StorageFault) as fault:
        store.ensure_absent_only()
    assert fault.value.code == "USER_KEY_QUARANTINED"


@pytest.mark.parametrize("field", ["subject", "device_uid", "fingerprint"])
def test_a_record_of_another_identity_is_reported_but_not_rewritten(tmp_path, field):
    _store(tmp_path).ensure()
    other = (_store(tmp_path, machine=("known", "test", "other")) if field == "fingerprint"
             else _store(tmp_path, **{field: "other"}))
    path = other.root / "key.json"
    before = _digest(path)
    assert other.ensure_absent_only()["state"] == "quarantined"
    assert _same(path, before)


def test_the_answer_follows_the_machine_rules_of_read_without_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "machine_fallback_fingerprint", lambda: "machine-a")
    _store(tmp_path).ensure()
    path = _store(tmp_path).root / "key.json"
    before = _digest(path)
    for machine in (("absent", "fallback-host-node", "changed-fallback"), ("known", "test", "machine-id")):
        assert _store(tmp_path, machine=machine).ensure_absent_only()["state"] == "unbound"
    assert _same(path, before)
    assert _store(tmp_path, machine=("known", "test", "machine-id")).load_for_signing().machine_fingerprint == "machine-id"


def test_an_unreadable_machine_creates_nothing(tmp_path):
    with pytest.raises(identity.UserKey.Error) as refused:
        _store(tmp_path, machine=("unreadable", "test", None)).ensure_absent_only()
    assert refused.value.code == "USER_KEY_ABSENT"
    assert not (_store(tmp_path).root / "key.json").exists()
