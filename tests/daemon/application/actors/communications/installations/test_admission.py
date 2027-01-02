"""An installation is independently verified before a member may be prepared."""

from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sqlite3
from threading import Barrier

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.runtime.harness.external.protocol import wire_bytes
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

from ..operator.rig import supervised as supervised, status
from ..operator.support import confirmation, operator as operator, prepare
from ..operator.test_switch import connected, release, start


def statement(operator, **changes):
    return {
        "purpose": "mobe.external.installation.v1",
        "protocol": "mobe.external.v1",
        "signer": "publisher",
        "keyId": "primary",
        "host": "installation",
        "hostRelease": {"publisher": "host-org", "package": "shell", "version": "1", "digest": "a" * 64},
        "pluginRelease": {"publisher": "plugin-org", "package": "bridge", "version": "2", "digest": "b" * 64},
        "publicKey": b64encode(operator.signer.public_key().public_bytes_raw()).decode(),
        "issuer": operator.login[0],
        "account": operator.login[1],
        "device": operator.app.node_id,
        "sequence": 1,
        "issuedAtMs": 100,
        "expiresAtMs": 200,
        "state": "active",
        **changes,
    }


def submit(operator, signing_key, **changes):
    body = statement(operator, **changes)
    envelope = {"statement": body, "signature": b64encode(signing_key.sign(wire_bytes(body))).decode()}
    return operator.app.agent_connector("installation", envelope)


def test_unverified_installation_does_not_register_or_launch(operator):
    del operator.app._communication_offers
    with pytest.raises(DaemonRequestError) as denied:
        submit(operator, operator.signer)
    assert denied.value.code == "CALLER_NOT_AUTHORIZED"
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    assert not operator.app.agents.get("foo") and not operator.launcher.launches


@pytest.fixture
def issuer(operator, monkeypatch):
    from mobe.core.app.application.actors.communications import installations

    publisher = Ed25519PrivateKey.generate()
    trust = installations.Publisher(
        publisher.public_key().public_bytes_raw(),
        ("host-org", "shell"),
        ("plugin-org", "bridge"),
        frozenset({("1", "a" * 64, "2", "b" * 64)}),
    )
    monkeypatch.setattr(installations, "PUBLISHERS", {("publisher", "primary"): trust})
    operator.time = 150
    monkeypatch.setattr(installations, "now_ms", lambda: operator.time)
    del operator.app._communication_offers
    return publisher


def test_publisher_decision_survives_restart_and_withdrawal_invalidates_confirmation(operator, issuer):
    from mobe.core.app.application.actors.communications.operator import authorize

    result = submit(operator, issuer)
    assert result == {
        "ok": True,
        "host": "installation",
        "sequence": 1,
        "expiresAtMs": 200,
        "state": "active",
        "fingerprint": sha256(operator.signer.public_key().public_bytes_raw()).hexdigest(),
    }
    assert not operator.app.agents.get("foo") and not operator.launcher.launches
    del operator.app._communication_installations
    offer = prepare(operator)
    assert offer["fingerprint"] == result["fingerprint"]
    proof = confirmation(operator, offer)
    assert submit(operator, issuer, state="revoked", sequence=2)["state"] == "revoked"
    with pytest.raises(DaemonRequestError):
        authorize(operator.app, "foo", proof)
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    assert not operator.app.agents.get("foo") and not operator.launcher.launches


@pytest.mark.parametrize(
    "change",
    [
        {"purpose": "other"},
        {"protocol": "other"},
        {"state": "other"},
        {"host": ""},
        {"host": " bad"},
        {"signer": "other"},
        {"keyId": "other"},
        {"device": "other"},
        {"account": "other"},
        {"issuer": "other"},
        {"issuedAtMs": 151},
        {"expiresAtMs": 150},
        {"expiresAtMs": 100},
        {"expiresAtMs": 100000000},
        {"sequence": 0},
        {"sequence": True},
        {"expiresAtMs": False},
        {"sequence": 2**53},
        {"unexpected": True},
        {"publicKey": "not-a-key"},
        {"publicKey": b64encode(b"x" * 33).decode()},
    ],
)
def test_invalid_or_out_of_scope_never_changes_members(operator, issuer, change):
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, **change)
    assert not operator.app.agents.get("foo") and not operator.launcher.launches
    assert not (operator.app.state_dir / "external-installations.sqlite3").exists()


@pytest.mark.parametrize("field", ["hostRelease", "pluginRelease"])
@pytest.mark.parametrize("changed", ["digest", "version", "publisher", "package"])
def test_pin_approved_release_pair_not_only_version(operator, issuer, field, changed):
    row = statement(operator)[field]
    row[changed] = "c" * 64 if changed == "digest" else "other"
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, **{field: row})
    with pytest.raises(DaemonRequestError):
        prepare(operator)


def test_signature_checked_again_on_equal_statement_and_withdrawal(operator, issuer):
    approved = submit(operator, issuer)
    assert submit(operator, issuer) == approved
    for change in [{}, {"sequence": 2, "state": "revoked"}]:
        with pytest.raises(DaemonRequestError):
            submit(operator, operator.signer, **change)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2, publicKey=b64encode(b"X" * 32).decode())
    assert prepare(operator)["fingerprint"] == approved["fingerprint"]


@pytest.mark.parametrize("initial", [False, True])
def test_late_withdrawal_is_terminal_even_if_the_release_is_retired(operator, issuer, initial, monkeypatch):
    from mobe.core.app.application.actors.communications import installations

    if initial:
        submit(operator, issuer)
    policy = installations.PUBLISHERS["publisher", "primary"]
    monkeypatch.setattr(
        installations, "PUBLISHERS", {("publisher", "primary"): replace(policy, releases=frozenset())}
    )
    operator.time = 250
    receipt = submit(operator, issuer, sequence=2, state="revoked")
    assert receipt["state"] == "revoked"
    del operator.app._communication_installations
    assert submit(operator, issuer, sequence=2, state="revoked") == receipt
    monkeypatch.setattr(installations, "PUBLISHERS", {("publisher", "primary"): policy})
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=3, expiresAtMs=400)
    with pytest.raises(DaemonRequestError):
        prepare(operator)


def test_same_serial_conflict_stops_only_for_signed_withdrawal(operator, issuer):
    submit(operator, issuer, sequence=2)
    for change in [{"sequence": 1}, {"expiresAtMs": 199, "sequence": 2}]:
        with pytest.raises(DaemonRequestError):
            submit(operator, issuer, **change)
    assert prepare(operator)["create"]
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2, state="revoked")
    with pytest.raises(DaemonRequestError):
        prepare(operator)


def test_concurrent_activation_and_withdrawal_cannot_revive_an_installation(operator, issuer):
    submit(operator, issuer)
    ready = Barrier(2)

    def race(state):
        ready.wait(timeout=5)
        try:
            return submit(operator, issuer, state=state, sequence=2)["state"]
        except DaemonRequestError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(race, ("active", "revoked")))
    assert results in [["active", "CALLER_NOT_AUTHORIZED"], ["CALLER_NOT_AUTHORIZED", "revoked"]]
    with pytest.raises(DaemonRequestError):
        prepare(operator)


def test_clock_rollback_requires_fresh_statement(operator, issuer):
    submit(operator, issuer)
    assert prepare(operator)["create"]
    operator.time = 149
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    operator.time = 151
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    submit(operator, issuer, sequence=2, issuedAtMs=151)
    assert prepare(operator)["create"]


def reopen(operator):
    del operator.app._communication_installations
    vars(operator.app).pop("_communication_offers", None)


@pytest.mark.parametrize("observation", ["active", "expired", "expired-replay", "conflicting-renewal"])
@pytest.mark.parametrize("first_after_restart", ["prepare", "replay"])
def test_reopened_clock_remembers_last_observation(operator, issuer, observation, first_after_restart):
    submit(operator, issuer)
    operator.time = 180 if observation == "active" else 200
    if observation == "active":
        assert prepare(operator)["create"]
    elif observation == "expired":
        with pytest.raises(DaemonRequestError):
            prepare(operator)
    elif observation == "expired-replay":
        with pytest.raises(DaemonRequestError):
            submit(operator, issuer)
    else:
        with pytest.raises(DaemonRequestError):
            submit(operator, issuer, expiresAtMs=300)

    reopen(operator)
    operator.time = 170
    with pytest.raises(DaemonRequestError) as denied:
        if first_after_restart == "prepare":
            prepare(operator)
        else:
            submit(operator, issuer)
    assert denied.value.code == "CALLER_NOT_AUTHORIZED"

    reopen(operator)
    operator.time = 201
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2, issuedAtMs=180, expiresAtMs=300)
    submit(operator, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
    assert prepare(operator)["create"]


def test_installation_from_before_clock_tracking_requires_new_proof(operator, issuer):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE installation_clock")
        db.execute("PRAGMA user_version=0")
    reopen(operator)
    operator.time = 170
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer)
    submit(operator, issuer, sequence=2, issuedAtMs=170)
    assert prepare(operator)["create"]


def test_clock_storage_failure_denies_use_without_replacing_evidence(operator, issuer):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        original = db.execute("SELECT * FROM installations").fetchall()
        db.execute("""CREATE TRIGGER reject_update BEFORE UPDATE ON installation_clock
                      BEGIN SELECT RAISE(ABORT, 'cannot save clock'); END""")
    operator.time = 180
    with pytest.raises(DaemonRequestError) as denied:
        prepare(operator)
    assert denied.value.code == "SERVICE_UNAVAILABLE"
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM installations").fetchall() == original


def test_rejected_rollback_survives_reopen_even_after_clock_catches_up(operator, issuer):
    submit(operator, issuer)
    operator.time = 149
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2)
    del operator.app._communication_installations
    operator.time = 151
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer)
    submit(operator, issuer, sequence=2, issuedAtMs=151)
    assert prepare(operator)["create"]


@pytest.mark.parametrize("cause", ["expires", "withdraw", "issuer", "upgrade"])
def test_live_session_rechecks_and_owner_can_release(supervised, issuer, monkeypatch, cause):
    from mobe.core.app.application.actors.communications import installations

    rig = supervised
    submit(rig, issuer)
    version = start(rig)
    with connected(rig) as (process, host):
        assert process.reachable() and process.read_run_facts().contact_current
        submit(rig, issuer, sequence=2, expiresAtMs=250)
        assert process.reachable()
        if cause == "withdraw":
            submit(rig, issuer, sequence=3, state="revoked")
        if cause == "issuer":
            monkeypatch.setattr(installations, "PUBLISHERS", {})
        if cause == "expires":
            rig.time = 250
        if cause == "upgrade":
            policy = installations.PUBLISHERS["publisher", "primary"]
            upgraded = replace(policy, releases=policy.releases | {("1", "a" * 64, "2", "c" * 64)})
            monkeypatch.setattr(installations, "PUBLISHERS", {("publisher", "primary"): upgraded})
            new_release = {**statement(rig)["pluginRelease"], "digest": "c" * 64}
            submit(rig, issuer, sequence=3, pluginRelease=new_release)
        assert not process.read_run_facts().contact_current
        assert not process.reachable()
    assert status(rig)["version"] == version
    assert release(rig, version)["state"] == "revoked"
    assert rig.app.agents.get("foo") is not None


def test_old_withdrawal_disables_without_lowering_highest_sequence(operator, issuer):
    submit(operator, issuer, sequence=4)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, state="revoked", sequence=2)
    del operator.app._communication_installations
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, state="revoked", sequence=3)
    assert submit(operator, issuer, state="revoked", sequence=5)["sequence"] == 5
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=6)


def test_clock_rollback_after_reopening_must_not_replace_approval(operator, issuer):
    submit(operator, issuer)
    del operator.app._communication_installations
    operator.time = 120
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2)
    with pytest.raises(DaemonRequestError):
        prepare(operator)


def test_installation_remains_private_to_original_login_and_device(operator, issuer, monkeypatch):
    submit(operator, issuer)
    original = operator.login
    operator.login = (original[0], "another", original[-1])
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    operator.login = original
    with monkeypatch.context() as patch:
        patch.setattr(operator.app, "node_id", "different")
        with pytest.raises(DaemonRequestError):
            prepare(operator)
    assert prepare(operator)["create"]


def test_unreadable_installation_keeps_denial_and_never_recreates(operator, issuer):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE installations SET digest='wrong'")
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2)
    assert not operator.app.agents.get("foo")
