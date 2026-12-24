"""Decide a manual member change against the version being saved (D-GROUP-MEMBER-COMMIT)."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum, auto
import hashlib
import json
from typing import TYPE_CHECKING

from mobe.core.domain.messaging.conversations.groups.model import (
    EVENT_MEMBER_ADDED, GroupEntry, SystemEvent,
)
from mobe.core.domain.messaging.conversations.record.blocks import ENTRY_MAX_BYTES
from mobe.core.domain.messaging.conversations.record.contracts import RecordUnavailable

if TYPE_CHECKING:
    from mobe.core.domain.messaging.conversations.groups.log import GroupRead

RESULT_PREFIX = "member-op:"


class MemberConflict(Exception):
    """The request no longer matches the confirmed target or an earlier result."""


class MemberIdentityChanged(MemberConflict):
    """A confirmed address or seat differs from the current admission."""


class MemberResult(Enum):
    INSERTED = auto()
    REPLAY = auto()
    UNCHANGED = auto()
    SUPERSEDED = auto()


def _binding(event: SystemEvent) -> tuple[str, str, str | None, str | None, str | None]:
    return (event.event, event.member_id, event.member.address if event.member else None,
            event.scope, event.seat)


def _require_authority(first: GroupRead, live: GroupRead, entry: GroupEntry, event: SystemEvent) -> None:
    manager = live.state.member(entry.sender)
    if (live.pending or live.group_id or live.root_writer != entry.writer
            or first.root_writer != live.root_writer or entry.sender != live.state.created_by
            or manager is None or not manager.manager):
        raise RecordUnavailable("group-admission-changed")
    scope = event.scope or first.member_scope
    if (live.member_scope or first.member_scope) and live.member_scope != scope:
        raise MemberIdentityChanged("group belongs to a different organization")


def _insert(values: dict[str, str], live: GroupRead, entry: GroupEntry, event: SystemEvent) -> None:
    at = max(entry.created_at_ms, live.entries[-1].created_at_ms + 1)
    if event.member:
        event = replace(event, member=replace(event.member, joined_at_ms=at))
    saved = replace(entry, created_at_ms=at, recorded_at_ms=at, system=event)
    line = saved.to_line().rstrip()
    if len(line.encode("utf-8")) > ENTRY_MAX_BYTES or GroupEntry.from_line(line) != saved:
        raise RecordUnavailable("invalid-group-block")
    values[entry.entry_id] = line


def _receipt(outcome: str, event: SystemEvent) -> str:
    binding = hashlib.sha256(json.dumps(_binding(event), separators=(",", ":")).encode()).hexdigest()
    return json.dumps({"outcome": outcome, "target": binding}, separators=(",", ":"))


def member_result(live: GroupRead, entry: GroupEntry) -> MemberResult | None:
    """Return the recorded outcome only for the original operation and target."""
    event = entry.system
    if event is None:
        raise ValueError("expected a member operation")
    receipt = dict(live.member_results).get(entry.entry_id)
    prior = next((row for row in live.entries if row.entry_id == entry.entry_id), None)
    if prior is not None:
        if (receipt is not None or prior.sender != entry.sender or not prior.system
                or _binding(prior.system) != _binding(event)):
            raise MemberConflict("idempotencyKey already names a different member")
        return MemberResult.REPLAY
    if receipt is not None:
        if receipt == _receipt("unchanged", event):
            return MemberResult.UNCHANGED
        if receipt == _receipt("superseded", event):
            return MemberResult.SUPERSEDED
        raise MemberConflict("idempotencyKey already names a different member")
    return None


def apply_member_change(
    values: dict[str, str], first: GroupRead, live: GroupRead, entry: GroupEntry,
) -> MemberResult:
    """Change only the supplied snapshot. A discarded attempt has no external effects."""
    event = entry.system
    if not event or event.event != EVENT_MEMBER_ADDED or not event.member or event.member.manager:
        raise ValueError("expected a manual addition")
    _require_authority(first, live, entry, event)
    target = event.member_id
    result = member_result(live, entry)
    if result is not None:
        return result
    marker = RESULT_PREFIX + entry.entry_id
    if entry.entry_id in values or marker in values or member_result(first, entry) is not None:
        raise RecordUnavailable("invalid-group-block")
    current = live.state.member(target)
    if current is not None:
        join = dict(live.state.join_ids)[target]
        admitted = next(row.system for row in live.entries if row.entry_id == join)
        if not admitted or admitted.seat != event.seat or current.address != event.member.address:
            raise MemberIdentityChanged("member identity has changed")
        values[marker] = _receipt("unchanged", event)
        return MemberResult.UNCHANGED
    if first.state.last_change(target) != live.state.last_change(target):
        values[marker] = _receipt("superseded", event)
        return MemberResult.SUPERSEDED
    _insert(values, live, entry, event)
    return MemberResult.INSERTED
