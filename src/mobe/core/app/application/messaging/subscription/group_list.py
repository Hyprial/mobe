"""The conversation list revision behind the ``groups`` frame (design group-list-notice-2026-12-23 §4, §10).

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

A private or Agent conversation adds one row when the account can first see it in its file (#1309), so
later messages change nothing and are not read.  The signal is the file's own commit or replication, not
the delivery queue.  "Not the account's" holds only for the addresses it was decided with, because signing
in again can add one; the revision's thread checks that, so a writer only looks in memory.  Every open
reads all of them again, which also starts this knowledge afresh.  When they cannot all be read, the
groups are still answered and ``ALL_DIRECT`` is read again later.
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
    if state.created_by is None or state.member(member_id) is None:
        return None
    if read.group_id:
        return {"title": state.title, "groupId": read.group_id}
    return {"title": state.title, "members": len(state.members), "join": dict(state.join_ids).get(member_id)}


ALL_DIRECT = "*"


class DirectConversations:
    """The rows of private and Agent conversations; only the revision's own thread writes ``_known``."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._known: dict[str, tuple[str, ...] | None] = {}

    def listed(self, cell: str) -> bool:
        return self._known.get(cell, ()) is None

    def rows(self, member_id: str, asked: frozenset[str] | None) -> dict[str, Mapping[str, object] | None]:
        from mobe.core.app.composition.agent_directory import UNREADABLE
        from ..inbox_surface.history import conversation_authority
        from ..inbox_surface.history.records import visible_cells_for

        everything = asked is None or ALL_DIRECT in asked
        cells = None if everything else frozenset(filter(is_cell_id_segment, asked or ()))
        if cells == frozenset():
            return {}
        try:
            keys = tuple(self._app._consumer_read_keys(member_id))
            if cells is not None:
                cells = frozenset(cell for cell in cells if self._known.get(cell) != keys)
            found = visible_cells_for(self._app, keys=keys, authority=conversation_authority(self._app), cells=cells)
        except Exception:  # noqa: BLE001 - read again later; the groups must not wait for them
            listed = (cell for cell, hidden in self._known.items() if hidden is None)
            return dict.fromkeys((ALL_DIRECT, *listed) if cells is None else cells, UNREADABLE)
        decided = {cell: None if seen else keys for cell, seen in found.items() if seen is not None}
        self._known = decided if cells is None else {**self._known, **decided}
        rows = {cell: UNREADABLE if seen is None else {"conversation": True} if seen else None
                for cell, seen in found.items()}
        return {**dict.fromkeys(asked or ()), **rows}


def group_list_revision(app: Any, hub: SubscriptionHub) -> AgentDirectoryRevision:
    from mobe.core.app.composition.agent_directory import AgentDirectoryRevision

    direct = DirectConversations(app)

    def rows(asked: frozenset[str] | None) -> dict[str, Mapping[str, object] | None]:
        from ..inbox_surface.groups import owner_member_id
        from ..inbox_surface.groups.requests import group_log

        if getattr(app, "_conversation_placement", None) is None:
            return {}
        log, member_id = group_log(app), owner_member_id(app)
        groups = log.groups() if asked is None else filter(is_group_id_segment, asked)
        found = {group_id: _row(log, group_id, member_id) for group_id in groups}
        return {**direct.rows(member_id, asked), **found}

    revision = AgentDirectoryRevision(rows, _GroupsHub(hub), name="group-list-revision", rescan_unknown=False)
    app._direct_conversations = direct
    return revision


def notify_group_list(app: Any, document: str) -> None:
    """A writer changed who is in ``document``, or its file or snapshot; the frame is inert until started."""
    if is_cell_id_segment(document) and (documents := getattr(app, "_conversation_documents", None)) is not None:
        documents.changed(document)
    if (revision := getattr(app, "_group_list", None)) is None:
        return
    if is_group_id_segment(document) or (
        is_cell_id_segment(document) and not app._direct_conversations.listed(document)
    ):
        revision.notice(document)
