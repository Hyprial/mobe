"""Resolve historical user-agent addresses and retained dispatch capability facts."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from mobe.kernel import canonical_user_uri, parse_agent_uri

from .ensure import local_user_agent
from .naming import USER_AGENT_TEMPLATE, is_user_agent, is_user_agent_address

__all__ = [
    "USER_TARGET_FACTS",
    "canonical_user_end",
    "user_target_capabilities",
]

USER_TARGET_FACTS: Mapping[str, Any] = MappingProxyType({"template": USER_AGENT_TEMPLATE})


def canonical_user_end(address: str, agents: Any = None) -> str:
    """``user:<owner>`` for a user agent address; other addresses unchanged.

    Any machine's name form is recognised by its text; with *agents* (this
    machine's registry) the local instance is recognised in every spelling.
    """

    if is_user_agent_address(address):
        parsed = parse_agent_uri(address)
        assert parsed is not None
        return canonical_user_uri(parsed[0])
    if agents is None or not isinstance(address, str) or not address:
        return address
    try:
        agent = agents.get(address)
    except Exception:  # noqa: BLE001 - an unresolvable address is not the user agent
        return address
    return canonical_user_uri(str(agent.owner)) if is_user_agent(agent) else address


def user_target_capabilities(app: Any) -> dict[str, Any]:
    """The capability facts dispatch admission sees for ``user:<owner>``.

    The local user agent's record facts, so a role-carrying message to the
    owner is refused like work aimed at the user agent; the template fact
    alone when the record cannot be read.
    """

    try:
        agent = local_user_agent(app.agents.list(), str(app.agents.owner))
    except Exception:  # noqa: BLE001 - admission still knows it is the user
        agent = None
    facts = getattr(agent, "capabilities", None)
    return dict(facts) if hasattr(facts, "items") else dict(USER_TARGET_FACTS)
