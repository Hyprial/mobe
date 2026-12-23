"""Every completed agent mutation that changed something names all agents it affected (#1665, P1-6)."""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path
import threading
import typing

import pytest

from mobe.core.domain.cells.kinds.agent.actor import ports
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.daemon.agent_directory.support import directory
from tests.daemon.composition.cells.registrar.support import watched
from tests.support.golden.app import golden_daemon as golden_daemon

ACTOR_SOURCES = Path(ports.__file__).parent
NOT_DRIVEN_HERE = {
    "cleanup-home": "command.name; needs a revoked home",
    "bind-config": "carries the agent projection",
    "mark-main": "carries the agent projection",
    "clear-restore": "carries the agent projection",
    "activity-binding-mismatch": "never changed",
    "activity-binding-aborted": "never changed",
    "activity-binding-matched": "same completion as activity",
}


@pytest.fixture
def app(golden_daemon, monkeypatch):
    app = boot_like_services(golden_daemon(bypass=False, links=False, bound_owner=True), monkeypatch)[0].app
    for index in range(3):
        app.agents.create(f"worker-{index}")
    return app


def _declared_operations() -> set[str]:
    """The literal ``operation=`` values of every ``_completed`` call in the agent actor."""

    found = set()
    for path in ACTOR_SOURCES.glob("_generation_*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "operation":
                found |= {item.value for item in ast.walk(node.value)
                          if isinstance(item, ast.Constant) and isinstance(item.value, str)}
    return found


def _drive(app) -> None:
    from mobe.identity import DestroyPlan

    agent = app.agents.create("driven")
    app.agents.save(dataclasses.replace(agent, model="other-model"))
    app.agents.rename("driven", "Driven")
    app.agents.record_activity("driven")
    app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")
    app._agent_liveness.release(agent.uri)
    app.agents.block_agent("driven", reason="provider-quota")
    app.agents.unblock_agent("driven")
    app.agents.suppress_restore(
        "driven", desired_generation="g", last_active_at_ms=1, idle_age_ms=2,
        restore_threshold_ms=1, activity_unknown=False)
    app.agents.record_session_ref(agent.uri, agent.entity_token, "session-1")
    app.agents.retire_session_refs(agent.uri, agent.entity_token, ("session-1",),
                                   reason="destroy", destroy_attempt="attempt")
    app.agents.rollback_retired_session_refs("attempt")
    plan = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, (), "1", None)
    reservation = app._reserve_agent_destroy(agent.actor)
    try:
        app.agents.save_destroy_plan(plan, (), reservation_token=reservation.reservation_token)
        app.agents.remove_destroy_plan(plan)
    finally:
        app._release_agent_destroy_reservation(reservation.reservation_token)
    app.agents.destroy("driven")


def test_every_changed_completion_names_its_agent(app, monkeypatch):
    domains, seen = app._agent_session_domains, []
    monkeypatch.setattr(domains, "_report_directory", lambda event: seen.append(getattr(event, "payload", event)))
    _drive(app)
    events = [event for event in seen if isinstance(event, ports.AgentMutationCompleted)]
    changed = [event for event in events if event.changed]
    assert [event.operation for event in changed if event.affected != ("driven",)] == []
    driven = {event.operation for event in changed}
    assert _declared_operations() - driven - NOT_DRIVEN_HERE.keys() == set()


def test_lifecycle_completions_name_the_agent_of_their_command(tmp_path):
    """The lifecycle outlet publishes ``operation`` from the registry, so it is driven here."""

    from mobe.identity import AgentActor, AgentRegistry
    from mobe.kernel import LifecycleMutationRequest
    from tests.support.actor_hosts import new_actor_host

    seen = []
    done = threading.Event()

    def publish(event):
        seen.append(event)
        done.set()

    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner="owner", machine="node")
    actor = AgentActor(registry, event_sink=publish, actor_host=new_actor_host())
    try:
        for step, payload in (
            ("create", ports.CreateAgentCommand("c", "foo")),
            ("bind", ports.BindAgentCommand("c", "agent:owner:node:foo", "claude", "interactive", "s1")),
            ("release", ports.ReleaseAgentCommand("c", "foo")),
            ("destroy", ports.DestroyAgentCommand("c", "foo")),
        ):
            done.clear()
            correlation = f"lifecycle:{step}:forward:0"
            actor.submit(LifecycleMutationRequest(correlation, f"{step}:forward:0", step, None, payload))
            assert done.wait(5.0), step
            result = seen[-1].payload
            assert (result.operation, result.changed, result.affected) == (step, True, ("foo",))
    finally:
        assert actor.drain(5.0).complete
        registry.close()


def test_only_the_rollback_command_does_not_carry_its_agent():
    """A new command without ``actor`` or ``name`` must name its agents itself, like the rollback."""

    commands = [item for item in typing.get_args(ports.AgentCommand) if dataclasses.is_dataclass(item)]
    nameless = {item.__name__ for item in commands
                if not {"actor", "name"} & {field.name for field in dataclasses.fields(item)}}
    publishes_no_mutation = {
        "AcquireAgentRuntimeLaunchCommand", "ReleaseAgentRuntimeLaunchCommand",
        "ReleaseAgentDestroyReservationCommand", "RetireAgentLifecycleReceiptCommand",
        "ConfirmAgentLifecycleReceiptCommand", "DefaultClaudeCredentialCommand",
    }
    assert nameless - publishes_no_mutation == {"RollbackRetiredAgentSessionRefsCommand"}


def test_a_rollback_over_two_agents_reconciles_both_and_nobody_else(app, monkeypatch):
    for name in ("worker-0", "worker-2"):
        agent = app.agents.require(name)
        app.agents.retire_session_refs(agent.uri, agent.entity_token, ("shared",),
                                       reason="destroy", destroy_attempt="attempt")
    with watched(app, monkeypatch) as work:
        assert app.agents.rollback_retired_session_refs("attempt") is True
        assert work.take() == (["worker-0", "worker-2"], 0)
        assert app.agents.rollback_retired_session_refs("attempt") is False
        assert work.take() == ([], 0)


def test_unchanged_events_the_directory_needs_still_send_one_frame_each(app, monkeypatch):
    """A re-bind that only moved ``lastActiveAtMs``, and a heartbeat back after expiry."""

    agent = app.agents.require("worker-1")

    def rebind():
        app._agent_liveness.bind(agent.uri, harness="claude", runtime="interactive", session_id="s1")

    rebind()
    registry, liveness = app._agent_session_domains._registry, app._agent_session_domains.agent._liveness
    now_ms, clock = registry.now_ms, liveness._clock
    with watched(app, monkeypatch) as work, directory(app) as frames:
        work.take()
        monkeypatch.setattr(registry, "now_ms", lambda: now_ms() + 61_000)
        rebind()
        assert frames.count() == 1
        assert work.take()[0] == []
        ahead = liveness.ttl_seconds + 1
        monkeypatch.setattr(liveness, "_clock", lambda: clock() + ahead)
        app.agents.record_activity("worker-1")
        assert frames.count() == 1
        assert work.take()[0] == []
