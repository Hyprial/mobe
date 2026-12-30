"""Reopen an interrupted resume with the production registration and serving gate."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.communications.operator.source import current_launch
from mobe.core.app.composition import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager.vocabulary import LifecycleState, LifecycleStepFailed
from mobe.core.app.terminals import HcTransportError
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle import test_restart_keeps_intent as restart
from tests.daemon.cells.actor.actor_support import wait_until
from ..rig import status
from ..test_native import (
    _close_test_applications as _close_test_applications,
    assert_stopped_resource,
    configured as configured,
    confirmed_end,
    operator as operator,
    real_rig as real_rig,
    retained as retained,
    supervised as supervised,
)
from ..test_switch import release, resume


def interrupted(rig, monkeypatch, home, stage):
    stopped = confirmed_end(rig)
    app = rig.app
    effects = app._lifecycle_manager._effects_engine
    perform = effects._perform
    launch = rig.launcher.start
    remove = rig.supervisor.stop_member_terminal
    copies = []
    errors = []

    def capture():
        host = type(rig.supervisor)()
        host.rows = rig.supervisor.rows
        host.core_absent = lambda: host.rows == ()
        try:
            restart._copy_restart_state(app.state_db, home)
        except Exception as error:
            errors.append(error)
            return
        copies.append(host)

    def starting(spec):
        if stage == "admitted":
            capture()
        process = launch(spec)
        if stage == "launched":
            capture()
        return process

    def step(operation, ordinal, planned, direction):
        if planned.name == "route.managed.ensure" and direction == "forward":
            raise LifecycleStepFailed("managed route failed")
        if planned.name == "harness.ensure" and direction == "compensation" and stage == "confirmed":
            capture()
        return perform(operation, ordinal, planned, direction)

    def removing(row, **kwargs):
        if stage == "removing":
            capture()
        remove(row, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(rig.launcher, "start", starting)
        patch.setattr(effects, "_perform", step)
        patch.setattr(rig.supervisor, "stop_member_terminal", removing)
        with pytest.raises(DaemonRequestError) as raised:
            resume(rig, stopped.connector_version)
    if errors:
        raise errors[0]
    assert copies, raised.value
    supervisor, = copies
    return stopped, supervisor


def reopen(home, rig, supervisor, monkeypatch, *, failed=None, wait=True):
    original = restart.application
    operations = []

    def boot(path):
        app = original(path)
        app._member_terminal_supervisor = supervisor
        app._bound_grantor = lambda _: rig.login
        app._communication_offers = rig.app._communication_offers
        journal = app._state_persistence.settled_journal
        if failed is None:
            operation, = journal.pending()
        else:
            assert not journal.pending()
            operation = failed
        assert journal.load(operation).target.retained_stopped is not None
        operations.append(operation)
        old_actor = restart.HarnessRuntimeActor

        def actor(*args, **kwargs):
            return old_actor(*args, **kwargs, agent_identity=AgentIdentityProjectionView(app._agent_session_domains))

        patch.setattr(restart, "HarnessRuntimeActor", actor)
        return app

    with monkeypatch.context() as patch:
        patch.setattr(restart, "application", boot)
        app, _, close = restart._boot(home, patch)
        if failed is not None:
            app._restore_done.clear()
            app._seed_agent_bindings()
            patch.setattr(app, "_announce_ready", lambda: None)
            patch.setattr(app, "_restore_in_background", lambda plans: None)
            app._open_gate_then_restore(lambda call, phase: call())
            assert app._restore_done.is_set(), app._restore_error
            if wait:
                for worker in app._restore_workers:
                    worker.join(5)
                    assert not worker.is_alive()
    return app, close, operations[0]


@pytest.mark.parametrize("stage", ["admitted", "confirmed", "launched", "removing"])
def test_restart_rolls_back_only_after_the_connector_is_gone(retained, monkeypatch, tmp_path_factory, stage):
    home = tmp_path_factory.mktemp("boot")
    stopped, supervisor = interrupted(retained, monkeypatch, home, stage)
    live = supervisor.rows
    assert len(live) == int(stage != "admitted")
    app, close, operation = reopen(home, retained, supervisor, monkeypatch)
    try:
        journal = app._state_persistence.settled_journal
        wait_until(lambda: operation not in journal.pending(), timeout=10.0)
        assert journal.state(operation) == LifecycleState.COMPENSATED, journal.result(operation).error
        assert not supervisor.rows
        assert supervisor.removed == list(live)
        assert journal.effect_done(operation, "harness.ensure", "compensation")
        assert_stopped_resource(app, stopped)
        assert status(SimpleNamespace(app=app))["state"] == "stopped"
    finally:
        close()


@pytest.mark.parametrize(("stage", "fault"), [
    ("admitted", "unknown"), ("launched", "different-launch"), ("confirmed", "unknown"),
    ("confirmed", "different-launch"), ("confirmed", "different-digest"),
    ("confirmed", "still-running"), ("removing", "unknown"),
])
def test_restart_does_not_return_a_stop_until_verified(retained, monkeypatch, tmp_path_factory, stage, fault):
    home = tmp_path_factory.mktemp("boot")
    stopped, supervisor = interrupted(retained, monkeypatch, home, stage)
    original = supervisor.rows
    supervisor.core_absent = lambda: False
    if fault == "unknown":
        supervisor.rows = None
    elif fault == "different-launch":
        supervisor.rows = (replace(original[0], launch_id="f" * 32),)
    elif fault == "different-digest":
        supervisor.rows = (replace(original[0], spec_digest="f" * 64),)
    else:
        supervisor.stop_member_terminal = lambda row, **kwargs: None
    checked = Event()
    clear = Event()
    snapshot = supervisor.member_roles_snapshot
    observations = []

    def inspect(keys):
        rows = snapshot(keys)
        if not clear.is_set():
            observations.append(rows)
            if len(observations) >= 2:
                checked.set()
        return rows

    supervisor.member_roles_snapshot = inspect
    app, close, operation = reopen(home, retained, supervisor, monkeypatch)
    journal = app._state_persistence.settled_journal
    try:
        assert checked.wait(5)
        assert not supervisor.removed
        assert not journal.effect_done(operation, "harness.ensure", "compensation")
        assert status(SimpleNamespace(app=app))["state"] == "needs-recovery"
        with pytest.raises(DaemonRequestError):
            current_launch(app, "foo", for_change=True)
    finally:
        clear.set()
        supervisor.rows = ()
        try:
            wait_until(lambda: operation not in journal.pending(), timeout=10.0)
            assert journal.state(operation) == LifecycleState.COMPENSATED
            assert_stopped_resource(app, stopped)
        finally:
            close()


def expire_rollback(retained, monkeypatch, tmp_path_factory, stage, *, denied=False):
    home = tmp_path_factory.mktemp("boot")
    stopped, supervisor = interrupted(retained, monkeypatch, home, stage)
    original = supervisor.rows
    supervisor.core_absent = lambda: False
    supervisor.rows = None
    app, close, operation = reopen(home, retained, supervisor, monkeypatch)
    try:
        engine = app._lifecycle_manager._effects_engine
        refused = Event()

        def decline(*args, **kwargs):
            refused.set()
            raise TimeoutError

        if denied:
            monkeypatch.setattr(engine._ports.harness, "fail_lifecycle", decline)
        engine._operation_deadline = 0.15
        journal = app._state_persistence.settled_journal
        wait_until(lambda: journal.state(operation) == LifecycleState.FAILED, timeout=8)
        failure = journal.result(operation)
        assert failure.error_code == "LIFECYCLE_COMPENSATION_TIMEOUT"
        assert not supervisor.removed
        assert status(SimpleNamespace(app=app))["state"] == "needs-recovery"
        with pytest.raises(DaemonRequestError):
            current_launch(app, "foo", for_change=True)
        if denied:
            assert refused.is_set()
            state = app.desired_state.load()
            assert not state.connector_stop_pending("foo")
            assert [r.status for r in state.harnesses if r.name == "foo"] == ["running"]
        saved = tmp_path_factory.mktemp("failed")
        restart._copy_restart_state(app.state_db, saved)
    finally:
        close()
    supervisor.rows = original
    return saved, stopped, supervisor, failure


@pytest.mark.parametrize("stage", ["launched", "confirmed"])
@pytest.mark.parametrize("gone", [False, True])
def test_restart_after_compensation_timeout_preserves_failure_but_recovers_stop(
    retained, monkeypatch, tmp_path_factory, stage, gone,
):
    home, stopped, supervisor, failure = expire_rollback(retained, monkeypatch, tmp_path_factory, stage)
    if gone:
        supervisor.rows = ()
    original = supervisor.rows
    operation = failure.operation_id
    app, close, _ = reopen(home, retained, supervisor, monkeypatch, failed=operation)
    try:
        assert app._state_persistence.settled_journal.result(operation) == failure
        assert not supervisor.rows
        assert supervisor.removed == list(original)
        assert_stopped_resource(app, stopped)
        assert status(SimpleNamespace(app=app))["state"] == "stopped"
        assert current_launch(app, "foo", for_change=True)[0] == stopped
    finally:
        close()


@pytest.mark.parametrize(("fault", "denied"), [
    (fault, denied) for fault in ("identity", "receipt", "owner", "unknown", "other-launch", "hc-unavailable")
    for denied in (False, True)
] + [("launch-input", True), ("session", True)])
def test_expired_compensation_cannot_clear_an_unverified_stop(retained, monkeypatch, tmp_path_factory, fault, denied):
    home, _, supervisor, failure = expire_rollback(retained, monkeypatch, tmp_path_factory, "confirmed", denied=denied)
    operation = failure.operation_id
    if fault == "unknown":
        supervisor.rows = None
    elif fault == "other-launch":
        supervisor.rows = (replace(supervisor.rows[0], launch_id="f" * 32),)
    elif fault == "hc-unavailable":
        def unavailable(keys):
            raise HcTransportError("disconnected")

        supervisor.member_roles_snapshot = unavailable
    else:
        database = home / "lifecycle-operations.sqlite3"
        assert database.is_file()
        with closing(sqlite3.connect(database)) as db, db:
            if fault == "identity":
                mutation = db.execute(
                    "UPDATE lifecycle_operations SET request_json=json_set(request_json, "
                    "'$.target.expectedEntityToken','replaced','$.observedEntityToken','replaced') "
                    "WHERE operation_id=?", (operation,),
                )
            elif fault in ("launch-input", "session"):
                field = "cwd" if fault == "launch-input" else "sessionRef"
                mutation = db.execute(
                    "UPDATE lifecycle_operations SET request_json=json_set(request_json, ?, 'replaced') "
                    "WHERE operation_id=?", (f"$.target.harness.{field}", operation),
                )
            elif fault == "owner":
                mutation = db.execute(
                    "UPDATE lifecycle_effects SET created_by_operation=0 WHERE operation_id=? "
                    "AND direction='forward' AND effect_name='harness.ensure'", (operation,),
                )
            else:
                mutation = db.execute(
                    "UPDATE lifecycle_effects SET attempt_token=attempt_token||'0' WHERE operation_id=? "
                    "AND direction='compensation' AND effect_name='harness.ensure'", (operation,),
                )
            assert mutation.rowcount == 1
    original = supervisor.rows
    app, close, _ = reopen(home, retained, supervisor, monkeypatch, failed=operation)
    try:
        assert app._state_persistence.settled_journal.result(operation) == failure
        assert not app._restore_targets
        assert not supervisor.removed and supervisor.rows == original
        assert status(SimpleNamespace(app=app))["state"] == "needs-recovery"
        with pytest.raises(DaemonRequestError):
            current_launch(app, "foo", for_change=True)
    finally:
        close()


@pytest.mark.parametrize("change", ["desired", "identity"])
def test_timed_out_stop_cannot_overwrite_an_update_during_the_hc_check(
    retained, monkeypatch, tmp_path_factory, change,
):
    home, _, supervisor, failure = expire_rollback(retained, monkeypatch, tmp_path_factory, "launched")
    application = restart.application
    supervisor.rows = ()
    changed = []

    def install(path):
        app = application(path)

        def inspect(keys):
            desired = app.desired_state
            if change == "desired":
                desired.set_mailbox_role(not desired.load().as_mailbox)
            else:
                agent = app.agents.require("foo")
                replacement = SimpleNamespace(actor=agent.actor, uri=agent.uri, entity_token="replaced")
                get = app.agents.get
                patch.setattr(app.agents, "get", lambda name: replacement if name == "foo" else get(name))
            changed.append(desired.load().as_mailbox)
            return ()

        supervisor.member_roles_snapshot = inspect
        return app

    with monkeypatch.context() as patch:
        patch.setattr(restart, "application", install)
        app, close, _ = reopen(home, retained, supervisor, monkeypatch, failed=failure.operation_id)
    try:
        assert len(changed) == 1 and app.desired_state.load().as_mailbox == changed[0]
        assert app._state_persistence.settled_journal.result(failure.operation_id) == failure
        assert status(SimpleNamespace(app=app))["state"] == "needs-recovery"
        with pytest.raises(DaemonRequestError):
            current_launch(app, "foo", for_change=True)
    finally:
        close()


@pytest.mark.parametrize("cut", ["checking", "persisting"])
def test_recovery_registration_cannot_occupy_the_compensating_launch(
    retained, monkeypatch, tmp_path_factory, cut,
):
    home = tmp_path_factory.mktemp("registration")
    stopped, supervisor = interrupted(retained, monkeypatch, home, "confirmed")
    entered, release = Event(), Event()
    if cut == "checking":
        owner, method = supervisor, "member_roles_snapshot"
    else:
        owner, method = type(retained.app.desired_state), "apply_harness_lifecycle"
    original = getattr(owner, method)

    def hold(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, method, hold)
    app, close, operation = reopen(home, retained, supervisor, monkeypatch)
    journal = app._state_persistence.settled_journal
    try:
        assert entered.wait(4)
        app._seed_agent_bindings()
        app._register_restore_targets()
        release.set()
        wait_until(lambda: operation not in journal.pending(), timeout=8)
        assert journal.state(operation) == LifecycleState.COMPENSATED, journal.result(operation).error
        assert not app._restore_targets
        assert not supervisor.rows
        assert_stopped_resource(app, stopped)
    finally:
        release.set()
        close()


def test_restart_after_denied_failure_settlement_keeps_the_timeout_and_checks_the_live_launch(
    retained, monkeypatch, tmp_path_factory,
):
    home, stopped, supervisor, failure = expire_rollback(
        retained, monkeypatch, tmp_path_factory, "confirmed", denied=True,
    )
    live = supervisor.rows
    assert len(live) == 1
    app, close, operation = reopen(home, retained, supervisor, monkeypatch, failed=failure.operation_id)
    try:
        assert not app._restore_targets
        assert app._state_persistence.settled_journal.result(operation) == failure
        assert supervisor.removed == list(live) and not supervisor.rows
        assert_stopped_resource(app, stopped)
        assert current_launch(app, "foo", for_change=True)[0] == stopped
        identity = app.agents.require("foo").uri
        app._inbox.member_deliveries = lambda *a, **kw: []
        app._inbox.expire_member_retries = lambda actor, member: True
        app.agent_org_listing = lambda params, *, listed: {"orgs": [], "agentId": app.agents.require("foo").agent_id}
        assert release(SimpleNamespace(app=app), stopped.connector_version)["state"] == "revoked"
        assert app.agents.require("foo").uri == identity
        assert app._state_persistence.settled_journal.result(operation) == failure
    finally:
        close()


def test_serving_can_answer_before_the_expired_stop_returns(retained, monkeypatch, tmp_path_factory):
    home, stopped, supervisor, failure = expire_rollback(retained, monkeypatch, tmp_path_factory, "confirmed")
    entered, release, expired = Event(), Event(), Event()
    original = supervisor.member_roles_snapshot

    def wait_for_host(keys):
        entered.set()
        if not release.wait(4):
            expired.set()
            return None
        return original(keys)

    supervisor.member_roles_snapshot = wait_for_host
    app, close, operation = reopen(home, retained, supervisor, monkeypatch, failed=failure.operation_id, wait=False)
    try:
        assert entered.wait(3)
        assert not expired.is_set()
        assert app._restore_done.is_set() and not app._restore_targets
        assert app.handle("ping", {})["nodeId"] == app.node_id
        with pytest.raises(DaemonRequestError):
            current_launch(app, "foo", for_change=True)
        assert not expired.is_set()
        release.set()
        for worker in app._restore_workers:
            worker.join(5)
            assert not worker.is_alive()
        assert app._state_persistence.settled_journal.result(operation) == failure
        assert_stopped_resource(app, stopped)
    finally:
        release.set()
        close()


@pytest.mark.parametrize("replaced", [False, True])
def test_a_held_launch_survives_one_more_restart_but_not_a_new_resource(
    retained, monkeypatch, tmp_path_factory, replaced,
):
    home, stopped, supervisor, failure = expire_rollback(
        retained, monkeypatch, tmp_path_factory, "confirmed", denied=True,
    )
    live = supervisor.rows
    supervisor.rows = None
    app, close, operation = reopen(home, retained, supervisor, monkeypatch, failed=failure.operation_id)
    again = tmp_path_factory.mktemp("next-boot")
    try:
        assert not app._restore_targets and not supervisor.removed
        assert app._agent_liveness.binding(app.agents.require("foo").uri) is None
        snapshot = app._state_persistence.projection()
        desired = snapshot.desired
        running, = desired.harnesses
        launch = next(r for r in desired.lifecycle_resources if r.resource_key == "harness:external:foo")
        with monkeypatch.context() as patch:
            patch.setattr(app._harnesses, "register_restore", lambda *_: pytest.fail("held member registered"))
            for reason in ("message", "by-hand"):
                assert app._restore_after_the_round(running, launch.resource_token, "trial", reason) is None
        if replaced:
            resources = tuple(replace(r, resource_token="new-generation") if r == launch else r
                              for r in desired.lifecycle_resources)
            app.desired_state.compare_and_save(
                replace(desired, lifecycle_resources=resources), expected_version=snapshot.version,
            )
        restart._copy_restart_state(app.state_db, again)
    finally:
        close()
    supervisor.rows = live
    app, close, operation = reopen(again, retained, supervisor, monkeypatch, failed=operation)
    try:
        assert app._state_persistence.settled_journal.result(operation) == failure
        if replaced:
            assert app._restore_targets == (running,)
            seeded = app._agent_liveness.binding(app.agents.require("foo").uri)
            assert seeded is not None and seeded.session_id == running.session_ref
            assert not supervisor.removed and supervisor.rows == live
            assert current_launch(app, "foo", for_change=True) == (running, "new-generation")
        else:
            assert not app._restore_targets
            assert supervisor.removed == list(live) and not supervisor.rows
            assert_stopped_resource(app, stopped)
    finally:
        close()
