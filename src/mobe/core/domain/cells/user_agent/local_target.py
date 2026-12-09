# Decision record (UA2, 2026-11-18; rulings R27 and the UA2 brief):
# - A message to the owner is an ordinary queued message.  The envelope keeps
#   ``user:<owner>`` as the target and sender string: that string is the
#   session principal the HTTP layer injects, so conversation ids, record
#   ends, history filters and ``peer`` stay exactly what they were.  The
#   machine-local user agent address never enters an envelope.
# - ``user:<owner>`` is delivered on this node only while this node holds the
#   owner's user agent.  The daemon then registers ``user:<owner>`` with its
#   local-first delivery transport as a local actor, so the durable outbox
#   hands rows to this node's inbox and never to the network.  Registration
#   is local only: nothing is announced.
# - Registration happens at composition and again after an ensure that found
#   or created the user agent (it is created on a thread after
#   ``daemon.ready``), and once more on demand when a send asks.  It is
#   idempotent per delivery transport: a new transport is registered anew.
# - A target or sender that is a user agent address is rewritten to
#   ``user:<owner>`` of that address's owner before conversation ids are
#   derived, so a reply addressed to another machine's instance lands with
#   the local actor and in the same conversation.  Recognition (UA4): any
#   machine's name form by its text; this machine's instance in every
#   spelling by its registry marker when the caller passes its registry
#   (the send and reply paths do; the pure group fold does not).  Another
#   machine's id form is an ordinary agent address until the merge step.
# - UA2b item 4: ``USER_TARGET_FACTS`` are the capability facts dispatch
#   admission sees for any ``user:`` target, on every node: a person is never
#   a worker, so a role is refused.
"""Bind ``user:<owner>`` to this node's user agent, and canonicalise its addresses."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from mobe.kernel import canonical_user_uri, parse_agent_uri

from .ensure import local_user_agent
from .lookup import local_user_agent_address
from .naming import USER_AGENT_TEMPLATE, is_user_agent, is_user_agent_address

__all__ = [
    "USER_TARGET_FACTS",
    "bind_local_user_target",
    "canonical_user_end",
    "user_target_capabilities",
]

USER_TARGET_FACTS: Mapping[str, Any] = MappingProxyType({"template": USER_AGENT_TEMPLATE})


_REGISTRATION = "_user_target_registration"
_DELIVERY = "_local_delivery"
_LOCK = threading.Lock()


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


def bind_local_user_target(app: Any) -> bool:
    """Register ``user:<owner>`` as a local actor once this node holds the user agent.

    Returns whether it is registered.  Needs the application's local-first
    delivery transport (``app._local_delivery``); without one, or without a
    local user agent, nothing is registered.
    """

    delivery = getattr(app, _DELIVERY, None)
    held = getattr(app, _REGISTRATION, None)
    if held is not None and held[0] is delivery:
        return True
    owner = getattr(app, "owner", None)
    if delivery is None or not owner:
        return False
    try:
        if local_user_agent_address(app.agents) is None:
            return False
    except Exception:  # noqa: BLE001 - an unreadable registry keeps today's path
        return False
    with _LOCK:
        held = getattr(app, _REGISTRATION, None)
        if held is None or held[0] is not delivery:
            registration = delivery.register_actor(canonical_user_uri(owner))
            setattr(app, _REGISTRATION, (delivery, registration))
    return True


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
