# S9 layer F (2026-12-09) deleted the SessionActor; the tests that drove it
# through register/bind are removed with it. The Agent-only cases stay.
from __future__ import annotations

from pathlib import Path
from mobe.core.domain.cells.kinds.agent import AgentActor, AgentRegistry
from mobe.core.domain.cells.kinds.agent.actor.ports import CreateAgentCommand
from mobe.kernel.impl.contracts.ports import PortAdmission, PortCommandRejected
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.kernel import HarnessLaunchSpec

from ..support import (
    ACTOR,
    NODE,
    OWNER,
)
from tests.support.actor_hosts import new_actor_host


def test_agent_restart_recovers_binding_and_drain_closes_admission(
    tmp_path: Path,
) -> None:
    database = tmp_path / "agents.sqlite3"
    registry = AgentRegistry(database, owner=OWNER, machine=NODE)
    address = registry.create("foo").uri
    assert address != ACTOR
    desired = DesiredStateStore(tmp_path / "desired.json")
    desired.upsert_harness(HarnessLaunchSpec("pi", "foo", True))

    events: list[object] = []
    actor = AgentActor(
        AgentRegistry(database, owner=OWNER, machine=NODE),
        event_sink=events.append,
        desired_state=desired,
        worker_running=lambda candidate: True if candidate == address else None, actor_host=new_actor_host(),
    )
    binding = actor.read_binding(address)
    assert binding is not None
    assert (binding.harness, binding.runtime) == ("pi", "interactive")
    assert actor.read_agent("foo").to_payload()["uri"] == address  # type: ignore[union-attr]

    assert actor.drain(1.0).complete is True
    admission = actor.submit(CreateAgentCommand("after-drain", "bar"))
    assert admission is PortAdmission.CLOSING
    rejection = next(
        event
        for event in events
        if isinstance(event, PortCommandRejected)
        and event.correlation_id == "after-drain"
    )
    assert rejection.admission is PortAdmission.CLOSING
    assert AgentRegistry(database, owner=OWNER, machine=NODE).get("bar") is None


