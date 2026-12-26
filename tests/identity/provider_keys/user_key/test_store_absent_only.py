"""A daemon start creates a signing key only for a home that never had one."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from mobe import identity
from mobe.core.domain.cells.kinds.user.user_key import store as module
from mobe.core.domain.cells.kinds.user.user_key.storage import database as database_module
from mobe.kernel import MachineIdentity
from tests.support.user_keys import (
    change_signing,
    current_signing,
    database,
    digest,
    drop_signing,
    forget_database,
    held,
    OldFiles,
    signing_rows,
)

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


def _store(tmp_path, machine=MACHINE, **fields):
    return identity.UserKey.Store(state_dir=tmp_path / "state", **{**FIELDS, **fields},
                                  identity=MachineIdentity(*machine))


def test_an_absent_key_is_created_once(tmp_path):
    store = _store(tmp_path)
    created = store.ensure_absent_only()
    before = digest(tmp_path / "state")
    assert created["state"] == "unbound" and created["publicKey"]
    assert store.ensure_absent_only() == created == store.ensure()
    assert digest(tmp_path / "state") == before


@pytest.mark.parametrize("state", ["unbound", "bound", "quarantined", "retired"])
def test_an_existing_record_is_returned_unchanged(tmp_path, state):
    store = _store(tmp_path)
    created = store.ensure()
    changes = {"state": state, **({"private_key": None} if state == "retired" else {})}
    change_signing(tmp_path / "state", created["keyId"], **changes)
    before = digest(tmp_path / "state")
    assert store.ensure_absent_only()["state"] == state
    assert digest(tmp_path / "state") == before
    count = len(signing_rows(tmp_path / "state"))
    assert count == 1


@pytest.mark.parametrize("content", ["", "{", "{}"])
def test_an_unreadable_record_is_never_replaced(tmp_path, content):
    store = _store(tmp_path)
    store.ensure()
    path = database(tmp_path / "state")
    path.write_text(content)
    with pytest.raises(identity.UserKey.Error):
        store.ensure_absent_only()
    unchanged = path.read_bytes() == content.encode()
    assert unchanged


def test_a_quarantined_copy_alone_also_prevents_a_new_key(tmp_path):
    store = _store(tmp_path)
    first = store.ensure()
    state = tmp_path / "state"
    change_signing(state, first["keyId"], state="retired", private_key=None)
    second = store.ensure()
    drop_signing(state, second["keyId"])
    with pytest.raises(identity.UserKey.Error) as refused:
        store.ensure_absent_only()
    absent = current_signing(state) is None
    assert refused.value.code == "USER_KEY_QUARANTINED" and absent


def test_an_old_archive_file_alone_also_prevents_a_new_key(tmp_path):
    store = _store(tmp_path)
    store.ensure()
    state = tmp_path / "state"
    OldFiles(state, store.owner).write_archive(current_signing(state))
    forget_database(state)
    with pytest.raises(identity.UserKey.Error) as refused:
        store.ensure_absent_only()
    assert refused.value.code == "USER_KEY_QUARANTINED" and not database(state).exists()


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
    with held(tmp_path / "state"):
        for operation in (store.ensure_absent_only, store.load_for_signing):
            with pytest.raises(identity.UserKey.Busy) as busy:
                operation(lock_timeout=0.05)
            assert busy.value.code == "USER_KEY_QUARANTINED"


def test_a_file_error_is_told_apart_from_a_quarantined_key(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.ensure()

    def fail(*_args, **_kwargs):
        raise OSError("disk")

    monkeypatch.setattr(database_module, "secure_private_directory", fail)
    with pytest.raises(identity.UserKey.StorageFault) as fault:
        store.ensure_absent_only()
    assert fault.value.code == "USER_KEY_QUARANTINED"


@pytest.mark.parametrize("field", ["subject", "device_uid", "fingerprint"])
def test_a_record_of_another_identity_is_reported_but_not_rewritten(tmp_path, field):
    _store(tmp_path).ensure()
    other = (_store(tmp_path, machine=("known", "test", "other")) if field == "fingerprint"
             else _store(tmp_path, **{field: "other"}))
    before = digest(tmp_path / "state")
    assert other.ensure_absent_only()["state"] == "quarantined"
    assert digest(tmp_path / "state") == before


def test_the_answer_follows_the_machine_rules_of_read_without_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "machine_fallback_fingerprint", lambda: "machine-a")
    _store(tmp_path).ensure()
    before = digest(tmp_path / "state")
    for machine in (("absent", "fallback-host-node", "changed-fallback"), ("known", "test", "machine-id")):
        assert _store(tmp_path, machine=machine).ensure_absent_only()["state"] == "unbound"
    assert digest(tmp_path / "state") == before
    assert _store(tmp_path, machine=("known", "test", "machine-id")).load_for_signing().machine_fingerprint == "machine-id"


def test_an_unreadable_machine_creates_nothing(tmp_path):
    with pytest.raises(identity.UserKey.Error) as refused:
        _store(tmp_path, machine=("unreadable", "test", None)).ensure_absent_only()
    assert refused.value.code == "USER_KEY_ABSENT"
    assert not database(tmp_path / "state").exists()
    assert not _store(tmp_path).root.exists()
