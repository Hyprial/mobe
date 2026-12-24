"""Only an explicit destroy request can authorize retirement."""

import pytest

from mobe.identity import (
    AgentActor,
    AgentMutationCompleted,
    DestroyAgentCommand,
    DestroyPlan,
)
from tests.identity.agents.home.roots.lifecycle.support import _AgentEvents
from tests.identity.agents.registry.cleanup.test_records import registry
from tests.support.actor_hosts import new_actor_host


@pytest.mark.parametrize("home", [False, True])
@pytest.mark.parametrize("reason", [None, "moved", "destroyed"])
def test_destroy_command_forwards_reason(tmp_path, home, reason):
    reg = registry(tmp_path, home)
    agent = reg.create("worker")
    events = _AgentEvents()
    actor = AgentActor(reg, event_sink=events, actor_host=new_actor_host())
    try:
        options = {} if reason is None else {"cleanup_reason": reason}
        actor.submit(
            DestroyAgentCommand("delete", agent.actor, agent.entity_token, **options)
        )
        assert events.wait("delete", AgentMutationCompleted).changed
        (record,) = reg.cell_cleanups()
        assert record.reason == (reason or "unknown")
    finally:
        assert actor.drain(5.0).complete
        reg.close()


def plan(agent):
    return DestroyPlan(
        agent.agent_id, agent.entity_token, agent.actor, (), "recorded", None
    )


@pytest.mark.parametrize("stored", ["matching", "none", "other-token"])
def test_settlement_is_destroyed_only_with_its_stored_plan(tmp_path, stored):
    reg = registry(tmp_path)
    try:
        agent = reg.create("worker")
        if stored == "other-token":
            reg.save_destroy_plan(plan(agent), ())
            agent = reg.rotate_secret_authority(agent.actor)
            (row,) = reg._db.execute("SELECT * FROM agent_destroy_plans").fetchall()
            assert row["name"] == agent.actor
            assert row["entity_token"] != agent.entity_token
        if stored == "matching":
            reg.save_destroy_plan(plan(agent), ())
        reg.prepare_destroy_settlement(agent.actor, agent.entity_token)
        assert reg.get(agent.actor) is None
        records = {record.agent_id: record.reason for record in reg.cell_cleanups()}
        assert records[agent.agent_id] == (
            "destroyed" if stored == "matching" else "landing-rolled-back"
        )
    finally:
        reg.close()


@pytest.mark.parametrize("field", ["owner", "machine"])
def test_a_record_of_another_owner_or_machine_is_not_current(tmp_path, field):
    reg = registry(tmp_path)
    try:
        agent = reg.create("worker")
        assert reg.destroy(agent.actor, cleanup_reason="destroyed")
        (own,) = reg.cell_cleanups()
        assert reg.cleanup_current(own)
        with reg._db:
            reg._db.execute(
                "UPDATE lifecycle_resources SET payload=json_set(payload,?,?) "
                "WHERE resource_key=?",
                (f"$.{field}", "other", "agent-cell-cleanup:" + agent.agent_id),
            )
        (copied,) = reg.cell_cleanups()
        assert getattr(copied, field) == "other" and copied.reason == "destroyed"
        assert not reg.cleanup_current(copied)
    finally:
        reg.close()
