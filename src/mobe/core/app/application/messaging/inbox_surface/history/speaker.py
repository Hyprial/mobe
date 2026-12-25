"""Name the Agent as the author of what its owner sent to themself for it (#2979).

``message reply --from user:<owner> --on-behalf-of <agent>`` answers the user as the user: the stored ``from`` and
``to`` are both the user, and only ``origin.onBehalfOf`` names the Agent.  A page that goes by ``from`` shows such an
answer as the user's own words.  The read therefore gives ``author``; rows are not rewritten, so stored answers get it
too.

``origin`` is part of the message body, so another sender can write anything there.  It counts only when both ends are
the reading user, who alone may act for an Agent, and only for an Agent address under the name this daemon serves.
The Agent need not be registered any more: a deleted one is still the one who spoke.  A recap keeps the author its
edit and publish rules go by.
"""

from __future__ import annotations

from typing import Any

from mobe.core.domain.messaging.conversations.ids import endpoint_key
from mobe.kernel import parse_agent_uri


def name_speaker(app: Any, reader_keys: tuple[str, ...], message: Any, entry: dict[str, Any]) -> dict[str, Any]:
    if entry.get("kind") != "message" or message.sender not in reader_keys or message.recipient not in reader_keys:
        return entry
    origin = entry.get("origin")
    if not isinstance(origin, dict) or origin.get("via") != "operator":
        return entry
    named = origin.get("onBehalfOf")
    agent = parse_agent_uri(named) if isinstance(named, str) else None
    if agent is not None and agent[0] == app.owner:
        entry["author"] = endpoint_key(named)
    return entry


__all__ = ["name_speaker"]
