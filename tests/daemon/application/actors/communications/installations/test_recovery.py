"""Exercise interrupted installation updates, connection launches and withdrawals through their public requests."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import sqlite3
from threading import Event
from time import sleep
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.app.application.actors.communications import installations
from mobe.core.app.application.actors.communications.selection import Selections
from mobe.core.app.composition import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager import LifecycleState
from mobe.core.runtime.ports import TerminalEvidence, external_wire
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle import test_restart_keeps_intent as restart
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

from ..operator.rig import external, status, supervised as supervised
from ..operator.support import operator as operator, prepare
from ..operator.test_native import configured as configured, takeover
from ..operator.test_switch import release, resume, start, switch
from .test_admission import issuer as issuer, reopen, submit
from .test_operator_readback import ASSIGNMENT, invoke


def change_time_on_relock(operator, monkeypatch, at, *, fail_after_rollback=None):
    connect = sqlite3.connect

    class TimedConnection(sqlite3.Connection):
        locks = 0
        failed = False

        def execute(self, sql, *args):
            locking = sql in {"BEGIN IMMEDIATE", "BEGIN EXCLUSIVE"}
            if self.failed and fail_after_rollback == "lock" and locking:
                raise sqlite3.OperationalError("database is locked")
            if self.failed and fail_after_rollback == "write" and sql.startswith("UPDATE installation_clock"):
                raise sqlite3.OperationalError("clock write failed")
            try:
                result = super().execute(sql, *args)
            except sqlite3.IntegrityError:
                self.failed = True
                raise
            if locking:
                self.locks += 1
                if self.locks == 2:
                    operator.time = at
            return result

    def timed_connect(path, *args, **kwargs):
        if "external-installations.sqlite3" in str(path):
            kwargs["factory"] = TimedConnection
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", timed_connect)


@pytest.mark.parametrize("replay", [False, True])
def test_activation_expiring_while_reacquiring_write_lock_is_rejected(operator, issuer, monkeypatch, replay):
    submit(operator, issuer, expiresAtMs=200 if replay else 300)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        original = db.execute("SELECT * FROM installations").fetchall()
    operator.time = 180
    with monkeypatch.context() as patch:
        change_time_on_relock(operator, patch, 200)
        with pytest.raises(DaemonRequestError) as error:
            submit(operator, issuer, sequence=1 if replay else 2)
    assert error.value.code == "CALLER_NOT_AUTHORIZED" and operator.time == 200
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM installations").fetchall() == original
        assert db.execute("SELECT observed FROM installation_clock").fetchone() == (200,)
    reopen(operator)
    if replay:
        with pytest.raises(DaemonRequestError):
            prepare(operator)
    else:
        assert prepare(operator)["create"]
        assert submit(operator, issuer, sequence=2, expiresAtMs=300)["sequence"] == 2


@pytest.mark.parametrize("journal", ["delete", "wal"])
@pytest.mark.parametrize("at", [150, 180])
def test_final_observation_is_committed_without_a_competing_writer_gap(operator, issuer, monkeypatch, at, journal):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    connect = sqlite3.connect
    with closing(connect(path)) as initial:
        assert initial.execute(f"PRAGMA journal_mode={journal}").fetchone() == (journal,)
    attempts = []

    class Probe(sqlite3.Connection):
        commits = 0

        def commit(self):
            super().commit()
            self.commits += 1
            if self.commits == 1:
                operator.time = at
            if self.commits == 2:
                with closing(connect(path, timeout=0)) as other:
                    with pytest.raises(sqlite3.OperationalError) as locked:
                        other.execute("BEGIN IMMEDIATE")
                    attempts.append(locked.value.sqlite_errorcode)

    def instrument(database, **kwargs):
        if "external-installations.sqlite3" in str(database):
            kwargs["factory"] = Probe
        return connect(database, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", instrument)
        assert submit(operator, issuer, sequence=2)["sequence"] == 2
    assert attempts == [sqlite3.SQLITE_BUSY]
    with closing(connect(path, timeout=0)) as other, other:
        other.execute("BEGIN IMMEDIATE")
        assert other.execute("SELECT observed FROM installation_clock").fetchone() == (at,)
        assert other.execute("SELECT highest FROM installations").fetchone() == (2,)


@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_waiting_for_a_writer_does_not_block_its_commit_or_admit_elapsed_proof(operator, issuer, monkeypatch, journal):
    submit(operator, issuer, expiresAtMs=300)
    path = operator.app.state_dir / "external-installations.sqlite3"
    connect = sqlite3.connect
    with closing(connect(path)) as initial:
        assert initial.execute(f"PRAGMA journal_mode={journal}").fetchone() == (journal,)
    start, occupied = Event(), Event()

    def writer():
        assert start.wait(3)
        with closing(connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE installation_clock SET observed=observed WHERE id=1")
            occupied.set()
            sleep(0.1)
            operator.time = 200

    class Contended(sqlite3.Connection):
        def commit(self):
            super().commit()
            if not start.is_set():
                start.set()
                assert occupied.wait(3)

    def instrument(database, **kwargs):
        if "external-installations.sqlite3" in str(database):
            kwargs["factory"] = Contended
        return connect(database, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", instrument)
        lock = pool.submit(writer)
        with pytest.raises(DaemonRequestError) as error:
            submit(operator, issuer, sequence=2)
        lock.result(timeout=3)
    assert error.value.code == "CALLER_NOT_AUTHORIZED"
    with closing(connect(path)) as db:
        assert db.execute("SELECT observed FROM installation_clock").fetchone() == (200,)
        assert db.execute("SELECT highest FROM installations").fetchone() == (1,)
    assert prepare(operator)["create"]


@pytest.mark.parametrize("at", [170, 200])
def test_failed_withdrawal_preserves_the_final_locked_observation(operator, issuer, monkeypatch, at):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER refuse_declaration BEFORE INSERT ON installations
                      BEGIN SELECT RAISE(ROLLBACK, 'cannot store declaration'); END""")
    operator.time = 180
    with monkeypatch.context() as patch:
        change_time_on_relock(operator, patch, at)
        with pytest.raises(DaemonRequestError) as error:
            submit(operator, issuer, sequence=2, state="revoked")
    assert error.value.code == "SERVICE_UNAVAILABLE" and operator.time == at
    reopen(operator)
    operator.time = 190
    with pytest.raises(DaemonRequestError):
        prepare(operator)


@pytest.mark.parametrize("failure", ["lock", "write"])
@pytest.mark.parametrize("at", [170, 200])
@pytest.mark.parametrize("first_read", ["prepare", "replay"])
def test_declaration_rollback_without_compensation_cannot_reopen_old_approval(
    operator, issuer, monkeypatch, failure, at, first_read,
):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        original = db.execute("SELECT * FROM installations").fetchall()
        db.execute("""CREATE TRIGGER refuse_declaration BEFORE INSERT ON installations
                      BEGIN SELECT RAISE(ROLLBACK, 'cannot store declaration'); END""")
    operator.time = 180
    with monkeypatch.context() as patch:
        change_time_on_relock(operator, patch, at, fail_after_rollback=failure)
        with pytest.raises(DaemonRequestError) as error:
            submit(operator, issuer, sequence=2, state="revoked")
    assert error.value.code == "SERVICE_UNAVAILABLE" and operator.time == at
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT * FROM installations").fetchall() == original
        db.execute("DROP TRIGGER refuse_declaration")
    reopen(operator)
    operator.time = 190
    with pytest.raises(DaemonRequestError):
        if first_read == "prepare":
            prepare(operator)
        else:
            submit(operator, issuer)
    reopen(operator)
    operator.time = 205
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=2, issuedAtMs=180, expiresAtMs=300)
    submit(operator, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
    assert prepare(operator)["create"]


@pytest.mark.parametrize("cause", ["login", "write"])
@pytest.mark.parametrize("observation", ["rollback", "expiry"])
def test_failed_update_retains_clock_and_original_declaration(operator, issuer, monkeypatch, cause, observation):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        before = db.execute("SELECT * FROM installations").fetchall()
        if cause == "write":
            db.execute("""CREATE TRIGGER refuse_declaration BEFORE INSERT ON installations
                          BEGIN SELECT RAISE(ROLLBACK, 'cannot store declaration'); END""")
    operator.time = 140 if observation == "rollback" else 200

    def login_changed():
        operator.login = (*operator.login[:2], 5)
        return operator.time

    with monkeypatch.context() as patch:
        if cause == "login":
            patch.setattr(installations, "now_ms", login_changed)
        with pytest.raises(DaemonRequestError) as error:
            submit(operator, issuer, sequence=2, state="revoked")
    assert error.value.code == ("SERVICE_UNAVAILABLE" if cause == "write" else "CALLER_NOT_AUTHORIZED")
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT * FROM installations").fetchall() == before
        db.execute("DROP TRIGGER IF EXISTS refuse_declaration")
    reopen(operator)
    operator.time = 170
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    operator.time = 205
    submit(operator, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
    assert prepare(operator)["create"]


def rotate(monkeypatch):
    current = installations.PUBLISHERS["publisher", "primary"]
    replacement = Ed25519PrivateKey.generate()
    policy = replace(current, key=replacement.public_key().public_bytes_raw())
    monkeypatch.setattr(installations, "PUBLISHERS", {("publisher", "next"): policy})
    return replacement


@pytest.mark.parametrize("state", ["active", "revoked"])
def test_offline_installation_skipping_publisher_rotation_accepts_new_evidence(operator, issuer, monkeypatch, state):
    original = submit(operator, issuer, sequence=3)
    replacement = rotate(monkeypatch)
    reopen(operator)
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, issuer, sequence=4)
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=3)
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=4, publicKey=b64encode(b"x" * 32).decode())
    new = submit(operator, replacement, keyId="next", sequence=4, state=state)
    assert new == {**original, "sequence": 4, "state": state}
    reopen(operator)
    if state == "active":
        assert prepare(operator)["fingerprint"] == original["fingerprint"]
    else:
        with pytest.raises(DaemonRequestError):
            submit(operator, replacement, keyId="next", sequence=5)


def test_key_rotation_cannot_reactivate_withdrawn_installation(operator, issuer, monkeypatch):
    submit(operator, issuer, sequence=2, state="revoked")
    replacement = rotate(monkeypatch)
    reopen(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=3)
    assert submit(operator, replacement, keyId="next", sequence=4, state="revoked")["state"] == "revoked"


def test_conflicting_withdrawal_after_rotation_keeps_highest_sequence(operator, issuer, monkeypatch):
    submit(operator, issuer, sequence=4)
    replacement = rotate(monkeypatch)
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=3, state="revoked")
    reopen(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=4, state="revoked")
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=5)


@pytest.mark.parametrize("field", ["signing_key", "signature", "digest"])
def test_rotation_still_checks_historical_evidence(operator, issuer, monkeypatch, field):
    submit(operator, issuer)
    replacement = rotate(monkeypatch)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"UPDATE installations SET {field}=?", (b"x" * 32,))
    reopen(operator)
    with pytest.raises(DaemonRequestError):
        submit(operator, replacement, keyId="next", sequence=2)


def test_rotation_rechecks_old_schema_before_caching_a_signing_key(operator, issuer, monkeypatch):
    submit(operator, issuer)
    path = operator.app.state_dir / "external-installations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE installations DROP COLUMN signing_key")
    reopen(operator)
    assert prepare(operator)["create"]
    replacement = rotate(monkeypatch)
    reopen(operator)
    with pytest.raises(DaemonRequestError):
        prepare(operator)
    assert submit(operator, replacement, keyId="next", sequence=2)["state"] == "active"


def interrupt_marker(rig, issuer, monkeypatch):
    submit(rig, issuer)
    request = external(rig)
    mark = Selections.mark_launch

    def interrupted(store, choice, *, started, **kwargs):
        if started:
            raise sqlite3.OperationalError("launch marker lost")
        return mark(store, choice, started=started, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Selections, "mark_launch", interrupted)
        with pytest.raises(DaemonRequestError):
            rig.app.start_agent(request)
    assert len(rig.supervisor.launches) == 1
    return request, {"name": "foo", "version": request["connector"]["version"], "operation": "connect"}


def reject_repair(rig, issuer, monkeypatch):
    _, query = interrupt_marker(rig, issuer, monkeypatch)
    rig.time = 200
    with pytest.raises(DaemonRequestError):
        resume(rig, query["version"])
    assert status(rig)["state"] == "needs-recovery"
    return query["version"]


@pytest.mark.parametrize("native", [False, True])
def test_rejected_marker_allows_a_verified_new_decision_without_release(configured, issuer, monkeypatch, native):
    rig = configured
    version = reject_repair(rig, issuer, monkeypatch)
    original, = rig.supervisor.rows
    agent = rig.app.agents.require("foo")
    if native:
        request = takeover(version)
    else:
        rig.time = 205
        submit(rig, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
        request = switch(rig, version)
    assert not rig.supervisor.removed and status(rig)["version"] == version
    assert rig.app.start_agent(request)["accepted"]
    assert rig.app.start_agent(request)["accepted"]
    assert rig.supervisor.removed == [original]
    assert rig.app.agents.require("foo").entity_token == agent.entity_token
    assert status(rig, operation="connect")["state"] == "superseded"
    assert status(rig)["version"] != version
    with pytest.raises(DaemonRequestError):
        resume(rig, version)
    if native:
        assert status(rig)["state"] == "native" and len(rig.launcher.launches) == 1
    else:
        assert len(rig.supervisor.launches) == 2
        query = dict(name="foo", operation="switch", version=request["connector"]["version"])
        assert invoke(rig, ASSIGNMENT, query)["agent"] == agent.uri


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("change", ["launch_id", "spec_digest", "core_id", "ref", "token"])
def test_rejected_marker_rechecks_source_before_handover(configured, issuer, monkeypatch, change, native):
    rig = configured
    version = reject_repair(rig, issuer, monkeypatch)
    original, = rig.supervisor.rows
    rig.time = 205
    submit(rig, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
    request = takeover(version) if native else switch(rig, version)
    with monkeypatch.context() as patch:
        if change == "token":
            journal = rig.app._state_persistence.settled_journal
            patch.setattr(journal, "forward_resource_token", lambda *args: "different")
        else:
            patch.setattr(rig.supervisor, "rows", (replace(original, **{change: "different"}),))
        with pytest.raises(DaemonRequestError):
            rig.app.start_agent(request)
        assert not rig.supervisor.removed and status(rig)["state"] == "needs-recovery"
    assert rig.app.start_agent(request)["accepted"]
    assert rig.supervisor.removed == [original]


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_rejected_handover_rechecks_a_surviving_terminal_after_deactivation(
    configured, issuer, monkeypatch, native, changed,
):
    rig = configured
    app = rig.app
    version = reject_repair(rig, issuer, monkeypatch)
    original, = rig.supervisor.rows
    uri = app.agents.require("foo").uri
    app._member_terminal_connector.communication(uri).detach()
    app._release_agent_binding(uri)
    app._seed_agent_bindings()
    assert app._agent_liveness.binding(uri) is None
    rig.time = 205
    submit(rig, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
    request = takeover(version) if native else switch(rig, version)
    execute = app._run_lifecycle_operation

    def surviving_terminal(operation):
        result = execute(operation)
        if operation.operation_id.startswith("member-handover:"):
            assert rig.supervisor.rows == (original,) and not rig.supervisor.removed
            if changed:
                rig.supervisor.rows = (replace(original, ref="different"),)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(app, "_run_lifecycle_operation", surviving_terminal)
        if changed:
            with pytest.raises(DaemonRequestError):
                app.start_agent(request)
            assert not rig.supervisor.removed and status(rig)["state"] == "stopping"
            rig.supervisor.rows = (original,)
            if not native:
                request = {"name": "foo", "harness": "external", "connector": {
                    "resume": True, "version": request["connector"]["version"],
                }}
        assert app.start_agent(request)["accepted"]
    assert rig.supervisor.removed == [original]
    assert status(rig, operation="connect")["state"] == "superseded"


@pytest.mark.parametrize("retry", ["original", "resume"])
def test_expired_marker_repair_requires_new_consent_even_after_renewal(supervised, issuer, monkeypatch, retry):
    rig = supervised
    request, query = interrupt_marker(rig, issuer, monkeypatch)
    version = query["version"]
    agent = rig.app.agents.require("foo")
    original, = rig.supervisor.rows
    rig.time = 200
    with pytest.raises(DaemonRequestError):
        if retry == "original":
            rig.app.start_agent(request)
        else:
            resume(rig, version)
    reopen(rig)
    rig.time = 205
    submit(rig, issuer, sequence=2, issuedAtMs=201, expiresAtMs=300)
    with pytest.raises(DaemonRequestError):
        rig.app.start_agent(request)
    with pytest.raises(DaemonRequestError):
        resume(rig, version)
    assert rig.store.phase_for(agent) == "needs-recovery"
    assert status(rig) == status(rig, operation="connect") == {
        "ok": True, "operation": "connect", "version": version, "state": "needs-recovery",
    }
    with pytest.raises(DaemonRequestError):
        invoke(rig, ASSIGNMENT, query)
    assert rig.app._member_terminal_connector.communication(agent.uri)._identity() is None
    assert len(rig.supervisor.launches) == 1 and not rig.supervisor.removed
    done = release(rig, version)
    assert done["state"] == "revoked" and release(rig, version) == done
    assert rig.supervisor.removed == [original] and not rig.supervisor.rows
    fresh = switch(rig, done["version"])
    assert rig.app.start_agent(fresh)["accepted"]
    assert len(rig.supervisor.launches) == 2 and rig.app.agents.require("foo").uri == agent.uri


@pytest.mark.parametrize("change", ["launch_id", "spec_digest", "core_id", "ref", "token", "incomplete"])
def test_rejected_repair_only_releases_the_original_completed_launch(supervised, issuer, monkeypatch, change):
    rig = supervised
    _, query = interrupt_marker(rig, issuer, monkeypatch)
    version = query["version"]
    rig.time = 200
    with pytest.raises(DaemonRequestError):
        resume(rig, version)
    journal = rig.app._state_persistence.settled_journal
    original, = rig.supervisor.rows
    with monkeypatch.context() as patch:
        if change == "token":
            patch.setattr(journal, "forward_resource_token", lambda *args: "different")
        elif change == "incomplete":
            result = journal.result

            def incomplete(op):
                receipt = result(op)
                return replace(receipt, state=LifecycleState.FAILED) if op.startswith("lifecycle-start:") else receipt

            patch.setattr(journal, "result", incomplete)
        else:
            patch.setattr(rig.supervisor, "rows", (replace(original, **{change: "different"}),))
        with pytest.raises(DaemonRequestError):
            release(rig, version)
        assert not rig.supervisor.removed and status(rig)["state"] == "needs-recovery"
    assert release(rig, version)["state"] == "revoked"
    assert rig.supervisor.removed == [original]


def test_reopened_daemon_can_release_a_rejected_launch(supervised, issuer, monkeypatch, tmp_path_factory):
    rig = supervised
    _, query = interrupt_marker(rig, issuer, monkeypatch)
    version = query["version"]
    rig.time = 200
    with pytest.raises(DaemonRequestError):
        resume(rig, version)
    home = tmp_path_factory.mktemp("again")
    restart._copy_restart_state(rig.app.state_db, home)
    with monkeypatch.context() as patch:
        app, launcher, close = restart._boot(home, patch)
        try:
            app._bound_grantor = lambda _: rig.login
            app._member_terminal_supervisor = rig.supervisor
            app._harnesses.actor._agent_identity = AgentIdentityProjectionView(app._agent_session_domains)
            app._inbox.expire_member_retries = rig.app._inbox.expire_member_retries
            app._inbox.member_deliveries = rig.app._inbox.member_deliveries
            app._seed_agent_bindings()
            assert Selections(app.state_dir).phase_for(app.agents.require("foo")) == "needs-recovery"
            assert release(SimpleNamespace(app=app), version)["state"] == "revoked"
            assert not launcher.launches and not rig.supervisor.rows and len(rig.supervisor.removed) == 1
        finally:
            close()


def test_reopened_daemon_repairs_launch_with_durable_receipt(supervised, issuer, monkeypatch, tmp_path_factory):
    rig = supervised
    request, query = interrupt_marker(rig, issuer, monkeypatch)
    home = tmp_path_factory.mktemp("again")
    restart._copy_restart_state(rig.app.state_db, home)
    with monkeypatch.context() as patch:
        app, launcher, close = restart._boot(home, patch)
        try:
            app._bound_grantor = lambda _: rig.login
            app._member_terminal_supervisor = rig.supervisor
            app._seed_agent_bindings()
            assert status(SimpleNamespace(app=app))["state"] == "needs-recovery"
            assert app.start_agent(request)["accepted"]
            assert invoke(SimpleNamespace(app=app), ASSIGNMENT, query)["agent"] == rig.app.agents.require("foo").uri
            assert not launcher.launches and len(rig.supervisor.launches) == 1
        finally:
            close()


def test_legacy_unmarked_choice_requires_its_bound_launch_receipt(supervised, issuer, monkeypatch):
    rig = supervised
    request, query = interrupt_marker(rig, issuer, monkeypatch)
    with closing(sqlite3.connect(rig.store.path)) as db, db:
        db.execute("ALTER TABLE selections DROP COLUMN launch")
    assert status(rig)["state"] == "needs-recovery"
    assert rig.app.start_agent(request)["accepted"]
    assert invoke(rig, ASSIGNMENT, query)["agent"] == rig.app.agents.require("foo").uri
    assert len(rig.supervisor.launches) == 1


def test_unsettled_marker_withholds_endpoint_and_authority(supervised, issuer, monkeypatch):
    rig = supervised
    _, query = interrupt_marker(rig, issuer, monkeypatch)
    version = query["version"]
    assert status(rig) == {"ok": True, "operation": "connect", "version": version, "state": "needs-recovery"}
    with pytest.raises(DaemonRequestError):
        invoke(rig, ASSIGNMENT, query)
    process = rig.app._member_terminal_connector.communication(rig.app.agents.require("foo").uri)
    assert process._identity() is None


def test_completed_launch_does_not_publish_a_pending_listener(supervised, issuer, monkeypatch):
    from mobe.core.app.terminals.connector.external.member import ConnectedMember

    rig = supervised
    submit(rig, issuer)
    with monkeypatch.context() as patch:
        patch.setattr(ConnectedMember, "bind_if_confirmed", lambda self: None)
        version = start(rig)
        assert status(rig) == {"ok": True, "operation": "connect", "version": version, "state": "needs-recovery"}
    rig.app._member_terminal_connector.communication(rig.app.agents.require("foo").uri).bind_if_confirmed()
    rig.supervisor.report(rig.supervisor.rows[0].launch_id, "blocked")
    assert status(rig)["state"] == "offline" and status(rig)["endpoint"]


def test_host_endpoint_requires_the_current_program_to_report_its_listener(supervised, issuer):
    rig = supervised
    submit(rig, issuer)
    version = start(rig)
    process = rig.app._member_terminal_connector.communication(rig.app.agents.require("foo").uri)
    assert process._listening
    rig.supervisor.report("previous-launch", "blocked")
    waiting = {"ok": True, "operation": "connect", "version": version, "state": "offline"}
    assert status(rig) == status(rig, operation="connect") == waiting
    query = {"name": "foo", "operation": "connect", "version": version}
    assigned = invoke(rig, ASSIGNMENT, query)
    launch = process.observed.launch_id
    rig.supervisor.report(launch, "working")
    assert status(rig) == waiting
    rig.supervisor.report(launch, "blocked")
    ready = status(rig, operation="connect")
    assert ready == {**waiting, "endpoint": str(external_wire.host_path(process.relay.path))}
    rig.supervisor.report(launch, "idle")
    assert status(rig) == ready
    rig.supervisor.status.clear()
    assert status(rig) == waiting
    assert invoke(rig, ASSIGNMENT, query) == assigned and len(rig.supervisor.launches) == 1


@pytest.mark.parametrize("retry", ["original", "resume"])
def test_launch_receipt_repairs_missing_marker_without_second_start(supervised, issuer, monkeypatch, retry):
    rig = supervised
    request, query = interrupt_marker(rig, issuer, monkeypatch)
    version = query["version"]
    assert (resume(rig, version) if retry == "resume" else rig.app.start_agent(request))["accepted"]
    assert rig.app.start_agent(request)["accepted"]
    assert invoke(rig, ASSIGNMENT, query)["agent"] == rig.app.agents.require("foo").uri
    rig.supervisor.report(rig.supervisor.rows[0].launch_id, "blocked")
    assert status(rig)["state"] == "offline" and status(rig).get("endpoint")
    assert rig.app._member_terminal_connector.communication(rig.app.agents.require("foo").uri)._listening
    assert len(rig.supervisor.launches) == 1 and not rig.supervisor.removed


@pytest.mark.parametrize("change", ["actor", "entity", "version", "token", "incomplete", "revoked", "wrong-operation"])
def test_marker_recovery_requires_exact_completed_launch(supervised, issuer, monkeypatch, change):
    rig = supervised
    request, query = interrupt_marker(rig, issuer, monkeypatch)
    journal = rig.app._state_persistence.settled_journal
    load = journal.load

    def another_launch(operation):
        resume = load(operation)
        target = resume.target
        if change == "actor":
            target = replace(target, actor="someone-else")
        elif change == "entity":
            target = replace(target, expected_entity_token="another")
        else:
            target = replace(target, harness=replace(target.harness, connector_version="f" * 32))
        return replace(resume, target=target)

    with monkeypatch.context() as patch:
        if change == "wrong-operation":
            request["connector"]["operation"] = "another"
        elif change == "revoked":
            submit(rig, issuer, sequence=2, state="revoked")
        elif change == "token":
            patch.setattr(journal, "forward_resource_token", lambda *args: "another")
        elif change == "incomplete":
            result = journal.result
            patch.setattr(journal, "result", lambda op: replace(result(op), state="failed"))
        else:
            patch.setattr(journal, "load", another_launch)
        with pytest.raises(DaemonRequestError):
            rig.app.start_agent(request)
    with pytest.raises(DaemonRequestError):
        invoke(rig, ASSIGNMENT, query)
    assert len(rig.supervisor.launches) == 1 and not rig.supervisor.removed


def interrupt_release(rig, version, monkeypatch):
    def stop_before_admission(*args, **kwargs):
        raise DaemonRequestError("SERVICE_UNAVAILABLE", "Before lifecycle admission")

    with monkeypatch.context() as patch:
        patch.setattr(rig.app, "_run_lifecycle_operation", stop_before_admission)
        with pytest.raises(DaemonRequestError):
            release(rig, version)
    assert status(rig)["state"] == "stopping" and not rig.supervisor.removed


@pytest.mark.parametrize("change", ["absent", "ended", "orgs"])
def test_retry_release_after_original_terminal_departure_or_org_change(supervised, monkeypatch, change):
    rig = supervised
    version = start(rig)
    (original,) = rig.supervisor.rows
    interrupt_release(rig, version, monkeypatch)
    if change == "absent":
        rig.supervisor.rows = ()
    elif change == "ended":
        rig.supervisor.rows = (replace(original, evidence=TerminalEvidence.PROGRAM_ENDED),)
    else:
        rig.orgs.append({"org": "new", "spaceId": "other", "listed": True})
    done = release(rig, version)
    assert done["state"] == "revoked" and release(rig, version) == done
    assert not rig.app.desired_state.load().harnesses
    assert len(rig.supervisor.launches) == 1


@pytest.mark.parametrize("change", ["unknown", "launch_id", "core_id", "ref", "spec_digest"])
def test_retry_release_refuses_another_or_uncertain_terminal(supervised, monkeypatch, change):
    rig = supervised
    version = start(rig)
    (original,) = rig.supervisor.rows
    interrupt_release(rig, version, monkeypatch)
    fields = {"evidence": TerminalEvidence.UNKNOWN} if change == "unknown" else {change: "other"}
    rig.supervisor.rows = (replace(original, **fields),)
    try:
        with pytest.raises(DaemonRequestError):
            release(rig, version)
        assert not rig.supervisor.removed and status(rig)["state"] == "stopping"
    finally:
        rig.supervisor.rows = (original,)
    assert release(rig, version)["state"] == "revoked"


def test_release_recorded_without_a_terminal_never_claims_one_later(supervised, monkeypatch):
    rig = supervised
    version = start(rig)
    original = rig.supervisor.rows
    rig.supervisor.rows = ()
    interrupt_release(rig, version, monkeypatch)
    rig.supervisor.rows = original
    with pytest.raises(DaemonRequestError):
        release(rig, version)
    assert not rig.supervisor.removed
    rig.supervisor.rows = ()
    assert release(rig, version)["state"] == "revoked"


def test_settled_release_still_cleans_original_terminal_after_org_change(supervised, monkeypatch):
    rig = supervised
    version = start(rig)
    (original,) = rig.supervisor.rows
    execute = rig.app._run_lifecycle_operation

    def retired(operation):
        execute(operation)
        rig.supervisor.rows = (original,)
        raise DaemonRequestError("SERVICE_UNAVAILABLE", "Stopped before orphan cleanup")

    with monkeypatch.context() as patch:
        patch.setattr(rig.app, "_run_lifecycle_operation", retired)
        with pytest.raises(DaemonRequestError):
            release(rig, version)
    assert status(rig)["state"] == "stopping" and not rig.app.desired_state.load().harnesses
    rig.orgs.append({"org": "new", "spaceId": "other", "listed": True})
    assert release(rig, version)["state"] == "revoked"
    assert not rig.supervisor.rows and rig.supervisor.removed[-1] == original
