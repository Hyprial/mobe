"""The login user-key step the daemon runs itself (Z-5), over the public identity face.

Real key store under ``tmp_path``; nothing outside it is touched.  The step must
create the same record the shell's login stage creates for the same inputs, must
be idempotent, must never mint substitutes for a missing prerequisite, and must
never put key material in its answer.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID

import pytest

import mobe.core.app.user_key.ipc as ipc_module
from mobe.core.app.user_key.ipc import compose, signer_for
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.kernel import atomic_json_write, ipc_errors, MachineIdentity
from mobe.identity import DeviceRecord, write_device_record
from mobe.kernel.impl.manysys.fs import account
from mobe.kernel.impl.manysys.fs.account import MachineIdentifier, MachineIdentityStatus
from tests.support.user_keys import current_signing, database, digest, signing_view

OWNER = "alice@test.invalid"
UID = UUID("12345678-1234-4234-8234-123456789abc").hex


def _home(tmp_path, *, user_id: str | None = "test-sub", device_uid: str | None = UID):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    settings = {
        "owner": OWNER,
        "identityMode": "oidc",
        "identityIssuer": "https://issuer.example.test",
    }
    if user_id is not None:
        settings["userId"] = user_id
    atomic_json_write(home / "settings.json", settings)
    device = DeviceRecord(
        "test-node",
        OWNER,
        "nodekey:server",
        "nodekey:client",
        device_uid=device_uid,
        name=None if device_uid is None else "synthetic-device",
    )
    write_device_record(home, device)
    return home, device


def _no_key_store(state) -> bool:
    return not database(state).exists() and not (state / "identity" / "user-keys").exists()


def test_the_daemon_creates_the_key_and_answers_secret_free(tmp_path):
    home, device = _home(tmp_path)
    state = tmp_path / "state"

    answer = ensure_login_user_key(home, state, OWNER, device)

    assert answer == {"state": "unbound", "code": ipc_errors.USER_KEY_UNBOUND}
    record = signing_view(state)
    assert (record["owner"], record["subject"], record["device_uid"]) == (
        OWNER,
        "test-sub",
        UID,
    )
    leaked = current_signing(state)["private_key"] in json.dumps(answer)
    assert not leaked
    assert ensure_login_user_key(home, state, OWNER, device) == answer
    assert signing_view(state)["key_id"] == record["key_id"]


def test_one_operation_uses_one_unreadable_machine_reading(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
):
    home, device = _home(tmp_path)
    state = tmp_path / "state"
    readings = [
        MachineIdentifier(MachineIdentityStatus.UNREADABLE, "test", None),
        MachineIdentifier(MachineIdentityStatus.KNOWN, "test", "machine"),
    ]
    calls = 0

    def read_identity():
        nonlocal calls
        calls += 1
        return readings.pop(0)

    monkeypatch.setattr(account, "host_machine_identifier", read_identity)

    result = ensure_login_user_key(home, state, OWNER, device)

    assert result["state"] == "unavailable"
    assert calls == 1
    assert _no_key_store(state)


def test_unreadable_identity_does_not_create_or_rewrite_user_key(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
):
    home, device = _home(tmp_path)
    state = tmp_path / "state"
    machine = MachineIdentifier(MachineIdentityStatus.UNREADABLE, "test", None)
    monkeypatch.setattr(account, "host_machine_identifier", lambda: machine)

    assert ensure_login_user_key(home, state, OWNER, device)["state"] == "unavailable"
    assert _no_key_store(state)


def test_absent_fallback_changes_keep_key_without_history_file(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
):
    home, device = _home(tmp_path)
    state = tmp_path / "state"
    reading = {"value": "fallback-a"}

    def identity():
        return MachineIdentifier(MachineIdentityStatus.ABSENT, "fallback-host-node", reading["value"])

    monkeypatch.setattr(account, "host_machine_identifier", identity)
    monkeypatch.setattr(account, "fallback_host_machine_identifier", lambda: reading["value"])
    ensure_login_user_key(home, state, OWNER, device)
    original = digest(state)
    assert original is not None

    reading["value"] = "fallback-b"
    ensure_login_user_key(home, state, OWNER, device)

    assert digest(state) == original


def test_known_identity_upgrades_current_host_fallback_without_new_key(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
):
    home, device = _home(tmp_path)
    state = tmp_path / "state"
    monkeypatch.setattr(
        account,
        "host_machine_identifier",
        lambda: MachineIdentifier(MachineIdentityStatus.ABSENT, "fallback-host-node", "fallback-a"),
    )
    monkeypatch.setattr(account, "fallback_host_machine_identifier", lambda: "fallback-a")
    ensure_login_user_key(home, state, OWNER, device)
    original = signing_view(state)

    monkeypatch.setattr(
        account,
        "host_machine_identifier",
        lambda: MachineIdentifier(MachineIdentityStatus.KNOWN, "linux-machine-id", "known"),
    )
    ensure_login_user_key(home, state, OWNER, device)
    upgraded = signing_view(state)

    assert upgraded["key_id"] == original["key_id"]
    assert upgraded["machine_fingerprint"] != original["machine_fingerprint"]


def test_signer_recomposes_after_unreadable_identity_recovers(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
):
    home, _device = _home(tmp_path)
    state = tmp_path / "state"
    machine = MachineIdentifier(MachineIdentityStatus.UNREADABLE, "test", None)
    known = MachineIdentifier(MachineIdentityStatus.KNOWN, "test", "machine")
    current = [machine]
    monkeypatch.setattr(account, "host_machine_identifier", lambda: current[0])
    monkeypatch.setattr(ipc_module, "machine_identity", lambda: MachineIdentity("unreadable", "test", None))
    app = SimpleNamespace(mobe_home=home, state_dir=state, owner=OWNER)
    first = compose(app)

    current[0] = known
    monkeypatch.setattr(ipc_module, "machine_identity", lambda: MachineIdentity("known", "test", "a" * 64))
    second = signer_for(app)

    assert second is not first
    assert second.store.fingerprint == "a" * 64


def test_a_missing_prerequisite_never_mints_a_substitute(tmp_path):
    home, device = _home(tmp_path, user_id=None)
    state = tmp_path / "state"

    assert ensure_login_user_key(home, state, OWNER, device)["state"] == "unavailable"
    assert ensure_login_user_key(home, state, OWNER, None)["state"] == "unavailable"
    foreign = DeviceRecord("n", "mallory@test.invalid", "nodekey:s", "nodekey:c")
    assert ensure_login_user_key(home, state, OWNER, foreign)["state"] == "unavailable"
    assert _no_key_store(state)


def test_a_device_without_a_device_uid_has_no_key(tmp_path):
    home, device = _home(tmp_path, device_uid=None)

    answer = ensure_login_user_key(home, tmp_path / "state", OWNER, device)

    assert answer == {"state": "unavailable", "code": ipc_errors.USER_KEY_ABSENT}
    assert _no_key_store(tmp_path / "state")


@pytest.mark.parametrize("mode", ["casdoor", "local-usage", None])
def test_key_creation_and_signer_require_an_oidc_subject(tmp_path, mode):
    home, device = _home(tmp_path)
    state = tmp_path / "state"
    path = home / "settings.json"
    settings = json.loads(path.read_text())
    settings["identityMode"] = mode
    atomic_json_write(path, settings)

    assert ensure_login_user_key(home, state, OWNER, device)["state"] == "unavailable"
    assert compose(SimpleNamespace(mobe_home=home, state_dir=state, owner=OWNER)).store.subject == ""
    assert _no_key_store(state)
