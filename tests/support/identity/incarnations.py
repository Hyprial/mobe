# Decision record (UUID addressing, ruling X; integrator rule for tests about
# a same-name successor incarnation, round 2):
# - After the id-form flip a forward destroy freezes the name, so a test can
#   no longer destroy and re-create a name to get "the same name, another
#   incarnation".  AgentRegistry.rotate_secret_authority gives exactly that:
#   the same actor with a new entity token (and, with the switch on, a new
#   a.<id> address), and it is the only same-name successor these tests use.
# - The daemon reads agents through the Agent actor's in-memory projection,
#   which only commands update; the registry rotation is not a command, so
#   the helper refreshes the projection the way the actor does after a
#   registry-level change.
"""Agent incarnations and ownership boundaries for daemon tests."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mobe.identity import Agent, AgentRegistry


def rotate_incarnation(app: Any, name: str) -> Any:
    """Give ``name`` a new incarnation and return the rotated record."""

    from mobe.core.domain.cells.kinds.agent.actor._base import _refresh_projection

    actor = app._agent_session_domains.agent
    rotated = actor._registry.rotate_secret_authority(name)
    _refresh_projection(
        actor._projection, actor._registry, actor._liveness, actor._version.bump()
    )
    return rotated


def create_foreign_agent(registry: AgentRegistry, home: Path) -> Agent:
    """Use another owner's registry to create an ordinary agent in the test database."""

    from mobe.identity import AgentRegistry

    with closing(AgentRegistry(
        registry.database, owner="other-owner", machine=registry.machine, mobe_home=home,
    )) as other:
        agent = other.create("foreign")
    assert agent.owner != registry.owner and agent.hosted_by is None
    assert registry.require(agent.actor) == agent
    return agent


__all__ = ["create_foreign_agent", "rotate_incarnation"]
