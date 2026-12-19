# Decision record (file header; no inline comments by repository rule):
# - Pure presence projection value types moved from core/edge/adapters/transport/transport/presence_actor.py
#   so domain/messaging wake coordination depends on runtime/ports rather than transport adapter impl.
"""Immutable presence projection and online-transition values."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PresenceProjection:
    generation: int
    actors: frozenset[str] = frozenset()
    mailboxes: frozenset[str] = frozenset()
    complete: bool = True
    rejected: int = 0
    online_sequence: int = 0


@dataclass(frozen=True, slots=True)
class ActorOnlineTransition:
    generation: int
    actor: str
    sequence: int = 0


__all__ = ["ActorOnlineTransition", "PresenceProjection"]
