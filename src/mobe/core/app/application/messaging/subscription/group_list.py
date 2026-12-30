"""The conversation list revision behind the ``groups`` frame (design group-list-notice-2026-12-23 §§4, 10).

Direct rows contain only visible document ids. The initial read uses the record index.
A local commit or replication notice checks only that document, never the delivery queue.

It is the agent directory's revision owner over other rows: one per group this account can
see, holding only what the list shows and a reader's own join id.  Messages and their time
are not in it, so ordinary chat changes nothing.  A writer's notice names the group, so one
arriving message or file costs one group's read, not the whole list.

A group whose file cannot be read now is ``UNREADABLE``: it keeps its last row and is read
again later, so it neither vanishes nor holds back another group's change.  A listing that
fails as a whole raises, which the revision owner retries.  A conversation inside a group
takes its members from the root, whose own row already changes with them, so its row names
the root instead; otherwise one member change would count once more at the next full read.
A notice for a group the account is not in changes nothing and reads that group alone.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from mobe.kernel import is_cell_id_segment, is_group_id_segment

from .hub import SubscriptionHub

if TYPE_CHECKING:
    from mobe.core.app.composition.agent_directory import AgentDirectoryRevision


class _GroupsHub:
    """The hub's ``groups`` side in the shape the revision owner drives."""

    def __init__(self, hub: SubscriptionHub) -> None:
        self._hub = hub

    @property
    def agents_demand(self) -> Callable[[], None] | None:
        return self._hub.groups_demand

    @agents_demand.setter
    def agents_demand(self, demand: Callable[[], None] | None) -> None:
        self._hub.groups_demand = demand

    def agents_wanted(self) -> bool:
        return self._hub.groups_wanted()

    def agents_changed(self) -> None:
        self._hub.groups_changed()


def _row(log: Any, group_id: str, member_id: str) -> Mapping[str, object] | None:
    from mobe.core.app.composition.agent_directory import UNREADABLE
    from mobe.core.domain.messaging.interface import RecordUnavailable

    try:
        read = log.read_status(group_id)
    except RecordUnavailable:
        return UNREADABLE
    if read.pending:
        return UNREADABLE
    state = read.state
    if state.created_by is None or not read.permits_reader(member_id) or state.member(member_id) is None:
        return None
    if read.group_id:
        return {"title": state.title, "groupId": read.group_id}
    return {"title": state.title, "members": len(state.members), "join": dict(state.join_ids).get(member_id)}


def _direct_rows(app: Any, member_id: str, cells: frozenset[str] | None) -> dict[str, Mapping[str, object] | None]:
    from mobe.core.app.composition.agent_directory import UNREADABLE
    from mobe.core.domain.messaging.interface import RecordUnavailable

    from ..inbox_surface.history import _thread_key, conversation_authority
    from ..inbox_surface.history.records import record_heads_for, record_messages_for

    keys, authority = app._consumer_read_keys(member_id), conversation_authority(app)
    if cells is None:
        heads, available = record_heads_for(app, keys=keys, authority=authority, thread_key=_thread_key(app))
        if not available:
            raise RecordUnavailable("conversation list unavailable")
        return {head.conversation_id: {"conversationId": head.conversation_id} for head in heads}

    rows: dict[str, Mapping[str, object] | None] = {}
    for cell in cells:
        messages, available, pending = record_messages_for(app, cell, keys=keys, authority=authority)
        if not available or pending:
            rows[cell] = UNREADABLE
        else:
            rows[cell] = {"conversationId": cell} if messages else None
    return rows


def group_list_revision(app: Any, hub: SubscriptionHub) -> AgentDirectoryRevision:
    from mobe.core.app.composition.agent_directory import AgentDirectoryRevision

    def rows(groups: frozenset[str] | None) -> dict[str, Mapping[str, object] | None]:
        from ..inbox_surface.groups import owner_member_id
        from ..inbox_surface.groups.requests import group_log

        if getattr(app, "_conversation_placement", None) is None:
            return {}
        member_id = owner_member_id(app)
        if groups is None:
            log = group_log(app)
            result = _direct_rows(app, member_id, None)
            result.update({key: _row(log, key, member_id) for key in log.groups()})
            return result
        cells = frozenset(key for key in groups if is_cell_id_segment(key))
        result = _direct_rows(app, member_id, cells) if cells else {}
        if changed := groups - cells:
            log = group_log(app)
            result.update({key: _row(log, key, member_id) for key in changed})
        return result

    return AgentDirectoryRevision(rows, _GroupsHub(hub), name="group-list-revision", rescan_unknown=False)


def notify_group_list(app: Any, document: str) -> None:
    """A writer changed who is in ``document``, or its file or snapshot; inert until started."""
    revision = getattr(app, "_group_list", None)
    if revision is not None and (is_group_id_segment(document) or is_cell_id_segment(document)):
        revision.notice(document)
