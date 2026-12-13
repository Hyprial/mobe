"""Filter retained user-agent records for listings and explicit lookups."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .naming import is_user_agent, is_user_agent_address

__all__ = ["census_agents", "listed_agents", "without_user_agents"]


def without_user_agents(actor_statuses: list[Any], records: Iterable[Any]) -> list[Any]:
    """*actor_statuses* without a user agent: it is never observed running.

    *records* is this machine's ``agents.list()``; its marked record is
    hidden by address, and any machine's name form by its text.
    """

    local = {str(agent.uri) for agent in records if is_user_agent(agent)}
    return [
        status for status in actor_statuses
        if not (str(status.get("actor", "")) in local
                or is_user_agent_address(str(status.get("actor", ""))))
    ]


def listed_agents(agents: list[Any]) -> list[Any]:
    """The agent records an agent listing or count shows: the user agent is hidden."""

    return [agent for agent in agents if not is_user_agent(agent)]


def census_agents(agents: list[Any], selector: object) -> list[Any]:
    """The records ``agent.home-census`` measures for its ``actor`` *selector*.

    The whole-node census (no selector) is a count and hides the user agent;
    a selector is an explicit lookup that the catalog binding narrows to the
    one named agent afterwards, so every record stays in.
    """

    return list(agents) if selector is not None else listed_agents(agents)
