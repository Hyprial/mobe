"""Confirmed inbox delivery routes for completed session turns."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TYPE_CHECKING

from mobe.kernel import MessageClass
from mobe.core.domain.messaging.inbox.envelope.rules import message_class_of

if TYPE_CHECKING:
    from .read import InboxReadProjection
    from ..contracts.ports import HostAttemptRecord


@dataclass(frozen=True, slots=True)
class TurnRoute:
    conversation_id: str
    turn_id: str
    message_ids: tuple[str, ...]
    member: str | None
    sender: str


class TurnRouteReader(Protocol):
    def turn_routes(
        self, actor: str, delivery_id: str, *, turn_id: str | None, member: str | None,
    ) -> tuple[TurnRoute, ...]: ...


def turn_routes(
    reads: InboxReadProjection, actor: str, delivery_id: str, *, turn_id: str | None, member: str | None,
) -> tuple[TurnRoute, ...]:
    """Resolve a confirmed member batch or a headless delivery without hook payload guesses."""
    if not actor or not delivery_id:
        return ()
    ids = [delivery_id]
    if member is not None:
        rows = reads.member_deliveries(actor, member, delivery_id=delivery_id, limit=1)
        if not rows:
            return ()
        confirmed, ids = rows[0]["turnId"], rows[0]["messageIds"]
        if not isinstance(confirmed, str) or not confirmed or (turn_id and turn_id != confirmed):
            return ()
        if not isinstance(ids, list) or not all(isinstance(mid, str) and mid for mid in ids):
            return ()
        turn_id = confirmed
    if not turn_id:
        return ()
    grouped: dict[tuple[str, str], list[str]] = {}
    for mid in ids:
        item = reads.harness_failure_original(mid)
        if item is None or item.recipient != actor or not item.conversation_id or not item.sender:
            return ()
        if item.intent == "system" or message_class_of(item) != MessageClass.INTERACTION:
            continue
        grouped.setdefault((item.conversation_id, item.sender), []).append(mid)
    return tuple(TurnRoute(cid, turn_id, tuple(mids), member, sender)
                 for (cid, sender), mids in grouped.items())


class MemberDeliveryReads:
    """Submission and turn projections share the facade's read-only connection factory."""

    _reads: InboxReadProjection

    def available_for_reminder(self, message_id: str) -> bool:
        return self._reads.available_for_reminder(message_id)

    def host_attempt(self, actor: str, member: str, delivery_id: str) -> HostAttemptRecord | None:
        return self._reads.host_attempt(actor, member, delivery_id)

    def member_deliveries(self, actor: str, member: str | None = None, *, after: int = 0, limit: int = 100):
        return self._reads.member_deliveries(actor, member, after=after, limit=limit)

    def turn_routes(
        self, actor: str, delivery_id: str, *, turn_id: str | None, member: str | None,
    ) -> tuple[TurnRoute, ...]:
        return turn_routes(self._reads, actor, delivery_id, turn_id=turn_id, member=member)

    def member_delivery(self, actor: str, member: str, delivery_id: str) -> dict[str, object] | None:
        rows = self._reads.member_deliveries(actor, member, delivery_id=delivery_id, limit=1)
        return rows[0] if rows else None
