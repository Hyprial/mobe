"""Seed registry records written by installations predating the User Cell cutover."""

from typing import Any

from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, local_user_agent


def retained_user_agent(registry: Any) -> Any:
    existing = local_user_agent(registry.list(), registry.owner)
    if existing is not None:
        return existing
    return registry.create(USER_AGENT_NAME, capabilities={"template": "user"})


def install_retained_user_agent(app: Any) -> Any:
    agent = retained_user_agent(app.agents)
    app._declare_persona_route(agent.uri)
    return agent
