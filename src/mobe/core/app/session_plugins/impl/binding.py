"""Genuine turn-to-conversation binding resolution without guessing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mobe.kernel import HookEvent, parse_agent_uri

from .contracts import ResolveConversationId, TurnCompletion

_HEADLESS_SOURCE = "daemon.turns"
_MEMBER_TURN_SOURCE = "daemon.member-turns"


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _canonical_agent(value: object) -> str | None:
    actor = _text(value)
    return actor if actor is not None and parse_agent_uri(actor) is not None else None


def _resolve_conv(
    *, agent_id: str, sender: str, legacy: str,
    resolver: ResolveConversationId | None, is_private: Callable[[str], bool] | None,
) -> str | None:
    if is_private is not None and is_private(legacy):
        return None
    if resolver is None:
        return legacy
    resolved = _text(resolver(agent_id=agent_id, sender=sender, legacy_conversation_id=legacy))
    if resolved is None or (is_private is not None and is_private(resolved)):
        return None
    return resolved


def _message_route(inbox: Any, message_id: str) -> tuple[str | None, str | None, bool]:
    if inbox is None:
        return None, None, False
    for name in ("harness_failure_original", "harness_failure_route"):
        reader = getattr(inbox, name, None)
        found = reader(message_id) if callable(reader) else None
        if found is not None:
            if getattr(found, "intent", None) == "system":
                return None, None, True
            return _text(getattr(found, "conversation_id", None)), _text(getattr(found, "sender", None)), True
    return None, None, False


def _resolve_headless(
    event: HookEvent, *, inbox: Any, resolver: ResolveConversationId | None,
    is_private: Callable[[str], bool] | None,
) -> tuple[TurnCompletion, ...]:
    payload = event.payload
    actor = _canonical_agent(event.actor)
    if actor is None or _text(payload.get("member")) is not None:
        return ()
    delivery_id = _text(payload.get("deliveryId"))
    turn_id = _text(payload.get("turnId")) or delivery_id
    if turn_id is None:
        return ()
    legacy, sender = None, None
    if delivery_id is not None and inbox is not None:
        conv, msg_sender, found = _message_route(inbox, delivery_id)
        if found:
            if conv is None:
                return ()
            legacy, sender = conv, msg_sender
    legacy = legacy if legacy is not None else _text(payload.get("conversation"))
    sender = sender if sender is not None else (_text(payload.get("sender")) or "")
    if legacy is None:
        return ()
    canonical = _resolve_conv(agent_id=actor, sender=sender, legacy=legacy, resolver=resolver, is_private=is_private)
    if canonical is None:
        return ()
    return (
        TurnCompletion(
            agent_id=actor, conversation_id=canonical, turn_id=turn_id,
            delivery_ids=(delivery_id,) if delivery_id is not None else (),
            started_at_ms=int(payload.get("startedAtMs", event.emitted_at_ms)),
            ended_at_ms=int(payload.get("endedAtMs", event.emitted_at_ms)),
            source=event.source, sender=sender, legacy_conversation_id=legacy,
        ),
    )


def _resolve_member(
    event: HookEvent, *, inbox: Any, resolver: ResolveConversationId | None,
    is_private: Callable[[str], bool] | None,
) -> tuple[TurnCompletion, ...]:
    payload = event.payload
    actor, delivery_id = _canonical_agent(event.actor), _text(payload.get("deliveryId"))
    if actor is None or delivery_id is None or inbox is None:
        return ()
    member = _text(payload.get("member"))
    message_ids: tuple[str, ...] = ()
    member_turn_id = None
    if member is not None:
        reader = getattr(inbox, "member_delivery", None)
        row = reader(actor, member, delivery_id) if callable(reader) else None
        if isinstance(row, dict):
            raw_ids = row.get("messageIds")
            if isinstance(raw_ids, (list, tuple)):
                message_ids = tuple(x for x in (_text(i) for i in raw_ids) if x is not None)
            member_turn_id = _text(row.get("turnId"))
    grouped: dict[str, tuple[list[str], str, str]] = {}
    for mid in message_ids or (delivery_id,):
        legacy, sender, _ = _message_route(inbox, mid)
        if legacy is None:
            continue
        canonical = _resolve_conv(agent_id=actor, sender=sender or "", legacy=legacy, resolver=resolver, is_private=is_private)
        if canonical is None:
            continue
        bucket = grouped.get(canonical)
        if bucket is None:
            grouped[canonical] = ([mid], sender or "", legacy)
        else:
            bucket[0].append(mid)
    if not grouped:
        return ()
    turn_id = _text(payload.get("turnId")) or member_turn_id or _text(payload.get("reportId")) or _text(payload.get("eventId")) or delivery_id
    event_id = _text(payload.get("eventId"))
    started, ended = int(payload.get("startedAtMs", event.emitted_at_ms)), int(payload.get("endedAtMs", event.emitted_at_ms))
    return tuple(
        TurnCompletion(
            agent_id=actor, conversation_id=cid, turn_id=turn_id, delivery_ids=tuple(ids),
            started_at_ms=started, ended_at_ms=ended, source=event.source,
            sender=sender, legacy_conversation_id=legacy, event_id=event_id, member=member,
        )
        for cid, (ids, sender, legacy) in grouped.items()
    )


def resolve_turn_bindings(
    event: HookEvent, *, inbox: Any = None,
    resolve_conversation_id: ResolveConversationId | None = None,
    is_private_conversation: Callable[[str], bool] | None = None,
) -> tuple[TurnCompletion, ...]:
    if event.event != "turn.completed" or _text(event.payload.get("status")) != "completed":
        return ()
    if event.source == _HEADLESS_SOURCE:
        return _resolve_headless(event, inbox=inbox, resolver=resolve_conversation_id, is_private=is_private_conversation)
    if event.source == _MEMBER_TURN_SOURCE:
        return _resolve_member(event, inbox=inbox, resolver=resolve_conversation_id, is_private=is_private_conversation)
    return ()


class TurnBindingResolver:
    def __init__(
        self, *, inbox: Any = None, resolve_conversation_id: ResolveConversationId | None = None,
        is_private_conversation: Callable[[str], bool] | None = None,
    ) -> None:
        self._inbox = inbox
        self._resolver = resolve_conversation_id
        self._is_private = is_private_conversation

    def __call__(self, event: HookEvent) -> tuple[TurnCompletion, ...]:
        return resolve_turn_bindings(
            event, inbox=self._inbox, resolve_conversation_id=self._resolver,
            is_private_conversation=self._is_private,
        )


__all__ = ["TurnBindingResolver", "resolve_turn_bindings"]
