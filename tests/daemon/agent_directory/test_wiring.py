"""The composition root installs the notice on every A.3 singleton writer (#1543)."""

from __future__ import annotations

from types import SimpleNamespace

from mobe.core.app.application import restore as restore_module
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.agent_directory.support import directory
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications, add_bound_routine, application, enable_routines,
)
from tests.support.golden.app import golden_daemon as golden_daemon


def test_each_singleton_writer_reports_to_this_daemon(golden_daemon):
    app = golden_daemon().app
    with directory(app) as frames:
        owners = {
            "agents": app._agent_session_domains,
            "restore policy": app._restore_policy,
            "desired state": app._state_persistence._desired_store,
        }
        for name, owner in owners.items():
            before = app._agent_directory.revision
            app._agent_directory._digests["probe"] = name
            owner.directory_notice()
            assert frames.count() == 1, name
            assert app._agent_directory.revision == before + 1, name


def test_adding_and_removing_a_real_routine_binding_sends_one_frame_each(tmp_path):
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    app.handle("agent.create", {"name": "dir-probe"})
    with directory(app) as frames:
        name = add_bound_routine(app, "first", "dir-probe")
        assert frames.count() == 1
        app.handle("routine.remove", {"name": name, "actor": "user:op"})
        assert frames.count() == 1


def test_an_attached_cell_registry_reports_new_snapshots_to_its_daemon():
    from mobe.core.app.composition.cells.wiring import attach_cell_actors
    from mobe.core.domain.cells.actor import CellActorSnapshot
    from tests.daemon.composition.cells import test_cell_runtime_wiring as fakes

    worker, notices = fakes._agent("dir-probe"), []
    app = SimpleNamespace(_actor_hosts=fakes._FakeHosts(fakes._FakeHost()), agents=fakes._Agents(worker),
                          _log=lambda *_args, **_kwargs: None,
                          _agent_directory=SimpleNamespace(notice=notices.append))
    registry = attach_cell_actors(app, fakes._HookRuntime(fakes.agent_cell(worker.agent_id), stale=True))
    assert registry is not None
    notices.clear()
    assert registry._snapshots.publish("probe", CellActorSnapshot("probe", "epoch-9", 1))
    assert notices == [None]


def test_the_harness_actor_projection_is_bound_through_its_port_client():
    from mobe.core.app.application.messaging.subscription import close_agent_directory, start_agent_directory
    from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
    from mobe.core.runtime.harness.actor.contracts import HarnessProjection

    projection = HarnessProjection()
    app = SimpleNamespace(_subscriptions=SubscriptionHub(), _agent_directory_rows=lambda actors: {},
                          _harnesses=SimpleNamespace(actor=SimpleNamespace(projection=projection)))
    start_agent_directory(app)
    try:
        with app._subscriptions.open(document=None, root=None, state=lambda: ("epoch", "serving"),
                                     authorize=lambda: None, agents=True):
            app._agent_directory._digests["probe"] = "x"
            projection.directory_notice()
            assert app._agent_directory.flush()
            assert app._agent_directory.revision == 1
    finally:
        close_agent_directory(app, timeout=2.0)
        projection.lifecycle_observations.close()


def test_restore_classification_reports_the_agents_whose_activity_became_unknown(golden_daemon, tmp_path, monkeypatch):
    app = golden_daemon().app
    agent = app.agents.create("dir-probe", cwd=str(tmp_path))
    monkeypatch.setattr(app, "_pac_restore_fact", lambda _actor: SimpleNamespace(terminal=False, pending_work=False, held_idle=False))
    monkeypatch.setattr(app, "_pending_restore_work", lambda _agent: False)
    notices = []
    monkeypatch.setattr(restore_module, "notify_agent_directory", lambda _app, actor=None: notices.append(actor))
    app._classify_activity_restore_specs((HarnessLaunchSpec("claude", agent.actor, True),))
    assert notices == [agent.actor]
