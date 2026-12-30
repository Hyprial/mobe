"""Reopen an interrupted resume before the new actor has any member registrations."""

from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.communications.operator.source import current_launch
from mobe.core.app.composition import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager.vocabulary import LifecycleState, LifecycleStepFailed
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
from ..test_switch import resume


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
        host.close_for_daemon_shutdown = lambda *args, **kwargs: None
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


def reopen(home, rig, supervisor, monkeypatch):
    original = restart.application
    operations = []

    def boot(path):
        app = original(path)
        app._member_terminal_supervisor = supervisor
        app._bound_grantor = lambda _: rig.login
        app._communication_offers = rig.app._communication_offers
        journal = app._state_persistence.settled_journal
        operation, = journal.pending()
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
