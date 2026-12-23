"""Review regressions through the startup, harness, and IPC paths."""

from pathlib import Path

import pytest

from mobe.core.app.application.startup import DaemonStartupPhase
from mobe.core.app.composition.agent_directory import normalized_agent_row
from mobe.core.app.composition.views import AgentIdentityProjectionView
from mobe.core.runtime.agent.home.provisioner import AgentHomeProvisioner
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.routing.presence.test_persona_network_presence import _application as route_application
from tests.identity.agents.registry.entity.support import (
    FakeSupervisor,
    _InlineLifecycleManager,
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    enable_routines,
)
from tests.identity.agents.registry.entity.test_recovery import _commit_test_destroy_plan
from tests.support.agent_destroy import destroy_agent

from .test_protocol import app as app, call
from .test_protocol import _isolated_environment as _isolated_environment


def _startup_application(tmp_path):
    app, _, _ = route_application(tmp_path)
    app._harnesses = FakeSupervisor()
    app._lifecycle_manager = _InlineLifecycleManager(app)
    enable_routines(app, app.state_dir)
    _TEST_APPLICATIONS.append(app)
    return app


@pytest.mark.parametrize("broken", [False, True], ids=["one-plan", "broken-neighbor"])
def test_startup_skips_binding_planned_agents_and_continues_deletion(tmp_path, monkeypatch, broken):
    app = _startup_application(tmp_path)
    names = ("broken", "worker") if broken else ("worker",)
    agents = []
    for name in names:
        app.handle("agent.create", {"name": name})
        agent = app.agents.require(name)
        agents.append(agent)
        app.desired_state.upsert_harness(HarnessLaunchSpec("pi", name, True, member=f"{name}-helper"))
        _commit_test_destroy_plan(app, agent)
    assert len(app.desired_state.load().harnesses) == len(names)
    assert all(spec.status == "running" for spec in app.desired_state.load().harnesses)
    app._close()
    app._close_home_lease()
    _TEST_APPLICATIONS.remove(app)
    app = _startup_application(tmp_path)

    if broken:
        read = app._read_workspace_summary_for_destroy

        def fail_broken(name):
            if name == "broken":
                raise OSError("synthetic workspace read failure")
            return read(name)

        monkeypatch.setattr(app, "_read_workspace_summary_for_destroy", fail_broken)

    app._restore_persona_routes()
    app._seed_agent_bindings()
    assert not app._seeded_member_routes
    assert all(agent.uri not in app._routes.registered() for agent in agents)
    assert all(app._agent_liveness.binding(agent.uri) is None for agent in agents)
    app._restore_then_open_gate(
        lambda restore, phase: restore() if phase is DaemonStartupPhase.RESTORE_HARNESSES else None
    )
    assert app._restore_done.is_set()
    assert app.agents.find_destroy_plan(agents[-1].agent_id) is None
    assert app.agents.get("worker") is None
    if broken:
        assert app.agents.find_destroy_plan(agents[0].agent_id)[0].last_error == "Deletion stopped at step 1"
        assert app.agents.get("broken") is not None


def test_destroy_stops_a_real_runtime_member_without_a_desired_row(real_rig, monkeypatch):
    app, launcher = real_rig
    monkeypatch.setattr(app._harnesses.actor, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    app.handle("agent.create", {"name": "worker"})
    agent = app.agents.require("worker")
    spec = HarnessLaunchSpec("pi", agent.actor, True, member="helper", cwd=app.test_workspace)
    assert app._harnesses.start(spec)
    member = app._harnesses.actor.read_harness("pi:helper")
    assert member is not None and member.running
    process = launcher.launches[-1][2]
    assert app.desired_state.load().harnesses == ()

    assert destroy_agent(app, agent.actor)["destroyed"] is True
    assert app._harnesses.actor.read_harness("pi:helper") is None
    assert not process.running
    assert app.agents.find_destroy_plan(agent.agent_id) is None


def _revoke_then_interrupt_cleanup(app, monkeypatch, name):
    def fail_cleanup(*args, **kwargs):
        raise OSError("synthetic cleanup I/O failure")

    with monkeypatch.context() as patch:
        patch.setattr(AgentHomeProvisioner, "cleanup", fail_cleanup)
        with pytest.raises(DaemonRequestError):
            destroy_agent(app, name)
    assert app.agents.get(name) is None
    assert app.agents.find_destroy_plan(name)[0].step == "4"


def test_continued_preview_warns_about_unverified_files_after_revocation(app, monkeypatch):
    workspace = Path(app.agents.resolve_workspace_path("worker"))
    probe = workspace / "still-here.txt"
    probe.write_text("retained until confirmed\n", encoding="utf-8")
    _revoke_then_interrupt_cleanup(app, monkeypatch, "worker")
    assert probe.is_file()

    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    assert preview["workspace"]["exists"] is True
    assert preview["workspace"]["path"] == str(workspace)
    assert preview["workspace"]["files"] >= 1 or (
        preview["workspace"]["unreadableEntries"] >= 1 and "may still be deleted" in preview["summary"]
    )
    assert str(workspace) not in preview["summary"] and probe.name not in preview["summary"]
    result = call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert result["workspace"]["deleted"] is True
    assert result["workspace"].get("absent") is not True
    assert not probe.exists()


@pytest.mark.parametrize("revoked", [False, True], ids=["live", "revoked"])
def test_agent_get_reuses_the_planned_directory_row(app, monkeypatch, revoked):
    call(app, "agent.rename", {"name": "worker", "displayName": "renamed"})
    agent = app.agents.require("worker")
    if revoked:
        _revoke_then_interrupt_cleanup(app, monkeypatch, agent.actor)
    else:
        _commit_test_destroy_plan(app, agent)
    row = next(row for row in call(app, "agent.list", {})["agents"] if row["agentId"] == agent.agent_id)
    assert row["status"] == "deleting"
    assert row["cwd"] is None
    for key in (agent.actor, agent.agent_id, agent.uri, agent.display_name):
        read = call(app, "agent.get", {"name": key})["agent"]
        assert normalized_agent_row(read) == normalized_agent_row(row)
