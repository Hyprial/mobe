"""U1-R2: repair local keys on serving relogin recovery without re-provisioning."""

from __future__ import annotations

import json

import pytest

from mobe.core.app.application.onboarding.lifecycle.recovery import ServingRecovery
from mobe.core.app.onboarding.operations.service import OperationService
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.kernel import machine_identity, resolve_node_id
from mobe.identity import (
    DeviceRecord,
    IdentityTransactionLock,
    MachineBinding,
    UserKey,
    device_key_path,
    read_device_record,
    read_identity_snapshot,
    write_device_record,
    write_machine_binding,
)
from mobe.kernel import IdentityTransactionBusy
from tests.shell.login.test_login_session_cli import _seed_login
from tests.support.runtime.environment import home_with_node_id
from tests.support.user_keys import current_signing, database, day, signing_rows, signing_view


@pytest.fixture
def existing(tmp_path, monkeypatch):
    home = home_with_node_id(tmp_path / "home")
    (home / "state").mkdir(mode=0o700)
    monkeypatch.setenv("MOBE_HOME", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home / "state"))
    monkeypatch.setenv("MOBE_OWNER", "")
    monkeypatch.setenv("MOBE_NETWORK_ISOLATED", "1")
    for name in (
        "HARNESS_SOCKET_PATH",
        "HARNESS_CONFIG",
        "MOBE_WORKER_ACTOR",
        "MOBE_WORKER_SESSION_REF",
        "MOBE_MANAGED_WORKER",
    ):
        monkeypatch.delenv(name, raising=False)
    _seed_login(home)
    private = device_key_path(home)
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(b"SYNTHETIC-NOT-A-DEVICE-KEY")
    private.chmod(0o600)
    uid = "12345678123442348234123456789abc"
    write_device_record(
        home,
        DeviceRecord(
            resolve_node_id(),
            "alice",
            "nodekey:server",
            "nodekey:client",
            device_uid=uid,
            name="test-node",
        ),
    )
    write_machine_binding(home, MachineBinding(machine_identity().fingerprint))
    operations = OperationService.open(home / "state" / "operations")
    subject = json.loads((home / "settings.json").read_text())["userId"]
    store = UserKey.Store(
        state_dir=home / "state",
        owner="alice",
        subject=subject,
        device_uid=uid,
        identity=machine_identity(),
    )
    return home, store, operations


class _ForbidProvisioner:
    def ensure(self, *, home, owner):
        del home, owner
        pytest.fail("existing valid device must not be re-provisioned")


def _recover(home, operations, *, user_key=ensure_login_user_key):
    recovery = ServingRecovery(
        operations=operations,
        home=home,
        identity_reader=read_identity_snapshot,
        device_reader=read_device_record,
        provisioner=_ForbidProvisioner(),
        user_key=user_key,
    )
    return recovery.recover_relogin("alice")


def test_plain_existing_login_initializes_then_reuses_key(existing):
    home, store, operations = existing
    first = _recover(home, operations)
    assert first["ready"] is True
    assert first["userKey"]["state"] == "unbound"
    record = signing_view(home / "state")
    assert record["device_uid"] == store.device_uid
    private = current_signing(home / "state")["private_key"]
    second = _recover(home, operations)
    assert second["ready"] is True
    count = len(signing_rows(home / "state"))
    assert count == 1
    leaked = private in json.dumps(first) + json.dumps(second)
    assert not leaked


def test_existing_login_storage_failure_does_not_fail_session(existing):
    home, store, operations = existing
    original = store.ensure()
    database(home / "state").chmod(0o644)
    blocked = _recover(home, operations)
    assert blocked["ready"] is True
    assert blocked["userKey"]["state"] == "unavailable"
    assert blocked["userKey"]["code"] == "USER_KEY_QUARANTINED"
    database(home / "state").chmod(0o600)
    recovered = _recover(home, operations)
    assert recovered["ready"] is True
    assert recovered["userKey"]["state"] == "unbound"
    assert signing_view(home / "state")["key_id"] == original["keyId"]


def test_existing_login_quarantines_copied_key(existing):
    home, store, operations = existing
    store.fingerprint = "synthetic-other-machine"
    old = store.ensure()
    private = current_signing(home / "state")["private_key"]
    recovered = _recover(home, operations)
    assert recovered["ready"] is True
    assert recovered["userKey"]["state"] == "unbound"
    current = signing_view(home / "state")
    assert current["key_id"] != old["keyId"]
    [aside] = [{name: value for name, value in row.items() if name != "private_key"}
               for row in signing_rows(home / "state") if not row["is_current"]]
    assert (aside["key_id"], aside["state"], aside["set_aside_on"]) == (
        old["keyId"], "quarantined", day().isoformat())
    leaked = private in json.dumps(recovered)
    assert not leaked


def test_relogin_recovery_initializes_user_key_under_identity_fence(existing):
    home, store, operations = existing
    seen: list[str] = []

    def fenced(target_home, state_dir, owner, device, identity):
        with pytest.raises(IdentityTransactionBusy):
            IdentityTransactionLock.acquire(target_home, timeout=0)
        result = ensure_login_user_key(target_home, state_dir, owner, device, identity)
        seen.append(result["state"])
        return result

    block = _recover(home, operations, user_key=fenced)
    assert seen == ["unbound"]
    assert block["userKey"]["state"] == "unbound"
    created = current_signing(home / "state") is not None
    assert created
