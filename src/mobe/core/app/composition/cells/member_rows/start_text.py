"""What a cell member is told at its start about itself and its colleagues.

"Next" is what the connections of the published cell snapshot say, else every
other harness member.  The Agent's own member shares the Agent's address, so it
can be written to only while it is the entry.  Nothing limits how often two
members answer each other, so the text says when not to answer (#2467).
"""

from __future__ import annotations

from typing import Any

from mobe.kernel import member_actor_uri


def member_start_text(app: Any, agent: Any, member: str) -> str | None:
    """The text for ``member`` (``launch_member_name``) of ``agent``; None when it is alone."""

    registry = getattr(app, "_cell_actor_registry", None)
    snapshot = registry.snapshot(agent.cell_id) if registry is not None and agent.cell_id else None
    if snapshot is None or snapshot.entry_member is None or member not in {item.name for item in snapshot.members}:
        return None
    entry, own = snapshot.entry_member, str(agent.uri)
    names = [item.name for item in snapshot.members
             if item.role == "harness" and (item.name != own or own in (entry, member))]
    others = [name for name in names if name != member]
    hops = {hop.to: ", ".join(sorted(hop.on)) for hop in snapshot.connections
            if hop.from_member == member and hop.to in others}
    if not others:
        return None
    label = {name: agent.actor if name == own else name for name in (entry, *names)}
    lines = [f"You are member {label[member]!r} of Agent {agent.actor!r}. Messages sent to the Agent go to its entry, "
             + ("which is you." if member == entry else f"{label[entry]!r}.")]
    for name in hops or others:
        address = own if name == own else app._agent_address(member_actor_uri(agent.actor, name), agent.owner)
        lines.append(f"Next member: {label[name]!r}{f' (for: {hops[name]})' if hops else ''}. To give it work, call "
                     f'harness_send(to="{address}", summary="<one line>", message="<the work>").')
    lines.append("Its answer comes back to you as a message. Answer a member with harness_reply; when no answer is "
                 "needed use harness_ack, so that two members do not answer each other for ever.")
    return "\n".join(lines)
