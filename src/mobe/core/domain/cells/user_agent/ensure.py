"""Identify retained registry records from installations before User Cell."""

from collections.abc import Iterable
from typing import Any

from .naming import is_user_agent


def local_user_agent(agents: Iterable[Any], owner: str) -> Any | None:
    """The local record marked as *owner*'s user agent, or None."""

    key = owner.removeprefix("user:")
    return next(
        (agent for agent in agents if is_user_agent(agent) and agent.owner == key),
        None,
    )
