"""Bind only confirmed delivery routes to a completed turn."""

from __future__ import annotations

from dataclasses import replace

from mobe.core.domain.messaging.interface import TurnRouteReader
from mobe.kernel import HookEvent, parse_agent_uri

from .contracts import ResolveConversationId, TurnCompletion


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def resolve_turn_bindings(
    event: HookEvent, *, inbox: TurnRouteReader,
    resolve_conversation_id: ResolveConversationId | None = None,
) -> tuple[TurnCompletion, ...]:
    payload = event.payload
    if event.event != "turn.completed" or payload.get("status") != "completed":
        return ()
    actor = _text(event.actor)
    delivery = _text(payload.get("deliveryId"))
    member = _text(payload.get("member"))
    if actor is None or parse_agent_uri(actor) is None or delivery is None:
        return ()
    if event.source != ("daemon.member-turns" if member else "daemon.turns"):
        return ()
    routes = inbox.turn_routes(actor, delivery, turn_id=_text(payload.get("turnId")), member=member)
    turns: dict[str, TurnCompletion] = {}
    for route in routes:
        cid = route.conversation_id
        if resolve_conversation_id is not None:
            cid = resolve_conversation_id(agent_id=actor, sender=route.sender, legacy_conversation_id=cid)
        if not cid:
            continue
        if previous := turns.get(cid):
            turns[cid] = replace(previous, delivery_ids=previous.delivery_ids + route.message_ids)
            continue
        turns[cid] = TurnCompletion(
            agent_id=actor, conversation_id=cid, turn_id=route.turn_id, delivery_ids=route.message_ids,
            started_at_ms=int(payload.get("startedAtMs", event.emitted_at_ms)),
            ended_at_ms=int(payload.get("endedAtMs", event.emitted_at_ms)),
            source=event.source, sender=route.sender, legacy_conversation_id=route.conversation_id,
            member=route.member, event_id=_text(payload.get("eventId")),
        )
    return tuple(turns.values())
