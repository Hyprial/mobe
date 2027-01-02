"""``conversations.history`` for a group: one page of its document (slice GC3).

Decision notes (group chat design draft §3.5; owner decisions §10; brief
GC3):

- The rows are the group document's entries, every writer and every home,
  in ``(createdAtMs, entryId)`` order; there is no queue merge.  The page
  engine is direct history's ``history_answer`` (modes, limits, cursors
  bound to the reader and the ``g.`` id), with the group entry projection.
- Access is membership: the reader (the conversation reads' caller, so
  with ``onBehalfOf`` the agent acted for) must be a current member; the
  owner always is. A partial log can confirm the owner who created the
  group, since that membership cannot be removed. Other callers need a
  complete log to confirm current membership. Local readers keep the full document.
  On a receiving peer the current join bounds each reader. Unknown group
  ``CONVERSATION_NOT_FOUND``, other reader ``CONVERSATION_NOT_MEMBER``, a
  document that cannot be read ``DAEMON_UNAVAILABLE``: there is no other
  source to fall back to, so ``recordAvailable`` is always true.
- An entry: ``from``, ``mentions`` and ``replyTo.from`` are member ids (for
  an agent this differs from 1:1 history, where ``from`` is an address);
  ``to`` is the group id, not an address; ``origin`` is empty.  A system
  entry (membership change) keeps ``kind: "message"`` with ``messageClass:
  "system"``, a plain sentence as ``message``, ``system: {event, memberId}``
  and ``intent: "request"`` (the entry schema requires an intent; nothing
  is owed on a system entry).  Names in the sentence are the display names
  the members were added with.
- ``threadId`` is null and ``legacyConversationId`` is the group id.
- Slice B1: group ``conversations.history`` answers ``memberNames``, the
  ``memberId -> displayName`` map computed by ``_names(entries)`` across the
  group document so every author, reply target, mention and membership-change
  subject on the page (including former members) has its display name.  1:1
  ``conversations.history`` never carries ``memberNames``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any

from mobe.core.domain.messaging.conversations.groups import (
    EVENT_CREATED,
    EVENT_MEMBER_ADDED,
    EVENT_MEMBER_LEFT,
    EVENT_MEMBER_REMOVED,
    GroupEntry,
    GroupRead,
    SystemEvent,
)

from mobe.core.domain.messaging.interface import (
    BlockOverlays,
    PersonalState,
    RecordUnavailable,
    ViewerState,
    apply_block_overlay,
    after_save,
    recap_fields,
)

from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, ipc_errors

from ..history import conversation_authority, history_answer
from .members import caller_member_id, member_id_of
from .requests import _member_read, _not_member, _unavailable, group_log, read_for_member, write_refused


@dataclass(frozen=True)
class _Row:
    """A group entry as the page engine walks it."""

    entry: GroupEntry

    @property
    def created_at_ms(self) -> int:
        return self.entry.created_at_ms

    @property
    def message_id(self) -> str:
        return self.entry.entry_id


def _read(rows: tuple[_Row, ...], *, after: tuple[int, str] | None = None,
          before: tuple[int, str] | None = None, limit: int = 50,
          newest_first: bool = False) -> tuple[_Row, ...]:
    def position(row: _Row) -> tuple[int, str]:
        return row.created_at_ms, row.message_id

    picked = [
        row for row in rows
        if (after is None or position(row) > after)
        and (before is None or position(row) < before)
    ]
    if newest_first:
        picked.reverse()
    return tuple(picked[:limit])


def _names(entries: tuple[GroupEntry, ...]) -> dict[str, str]:
    names: dict[str, str] = {}
    for entry in entries:
        member = entry.system.member if entry.system is not None else None
        if member is not None:
            names.setdefault(member.member_id, member.display_name or member.member_id)
    return names


def _sentence(entry: GroupEntry, event: SystemEvent, names: dict[str, str]) -> str:
    author = names.get(entry.sender, entry.sender)
    member = names.get(event.member_id, event.member_id)
    return {
        EVENT_CREATED: f'{author} created the group "{event.title or ""}"',
        EVENT_MEMBER_ADDED: f"{author} added {member}",
        EVENT_MEMBER_REMOVED: f"{author} removed {member}",
        EVENT_MEMBER_LEFT: f"{member} left",
    }.get(event.event, "")


def interaction_content(entry: GroupEntry, overlays: BlockOverlays | None) -> dict[str, Any]:
    """Project the text and block fields visible in this group read."""

    document: dict[str, Any] = {"kind": "message", "message": ""}
    if entry.kind == "recap":
        document.update(recap_fields(entry.entry_id, entry.sender, entry.tags))
    if entry.body_omitted is not None:
        document["bodyOmitted"] = entry.body_omitted
    else:
        document["message"] = entry.body.decode("utf-8", errors="replace")
    return apply_block_overlay(
        document,
        block_id=entry.entry_id,
        kind=document["kind"],
        overlays=overlays,
        author=entry.sender,
    )


def _entry_json(
    row: _Row, *, names: dict[str, str], overlays: BlockOverlays | None = None
) -> dict[str, Any]:
    entry = row.entry
    document: dict[str, Any] = {
        "kind": "message",
        "messageId": entry.entry_id,
        "conversationId": entry.conversation_id,
        "from": entry.sender,
        "to": entry.conversation_id,
        "intent": entry.intent or "request",
        "createdAtMs": entry.created_at_ms,
        "message": "",
        "origin": {},
        "messageClass": entry.message_class,
    }
    if entry.system is not None:
        document["message"] = _sentence(entry, entry.system, names)
        document["system"] = {"event": entry.system.event, "memberId": entry.system.member_id}
        return document
    document.update(interaction_content(entry, overlays))
    if entry.reply_to is not None:
        document["replyTo"] = entry.reply_to.to_json()
    if entry.mentions:
        document["mentions"] = list(entry.mentions)
    return document


def projected_history(read: GroupRead, reader: str) -> tuple[dict[str, Any], ...]:
    """Read the feed and replies from the same filtered projection as the corresponding chat cards."""
    entries = read.for_member(reader).entries
    names = _names(entries)
    return tuple(_entry_json(_Row(row), names=names, overlays=read.overlays) for row in entries if not row.system)


def group_history_member(app: Any, subject: str, group_id: str) -> tuple[Any, str]:
    reader = member_id_of(app, subject)
    read = _member_read(app, group_id, reader)[0]
    return read, reader


def group_history(app: Any, method: str, params: dict[str, Any],
                  trusted_origin: str | None) -> dict[str, Any]:
    """``conversations.history`` for the group *params* names."""

    caller = app._history_caller(method, params, trusted_origin)
    group_id = str(params["conversationId"])
    read, reader = group_history_member(app, str(caller.subject), group_id)
    state = read.state
    visible = read.for_member(reader).entries
    rows = tuple(_Row(entry) for entry in visible)
    names = _names(read.root_entries or read.entries)
    if read.projected_joins is not None:
        included = {member.member_id for member in state.members}
        for entry in visible:
            included.add(entry.sender)
            included.update(entry.mentions)
            if entry.system:
                included.add(entry.system.member_id)
            if entry.reply_to:
                included.add(entry.reply_to.sender)
        names = {mid: name for mid, name in names.items() if mid in included}
        names.update({member.member_id: member.display_name or member.member_id for member in state.members})
    page = history_answer(
        params,
        read=partial(_read, rows),
        participant=caller.subject,
        conversation_id=group_id,
        classed=True,
        project=partial(_entry_json, names=names, overlays=read.overlays),
    )
    return {
        **page,
        "legacyConversationId": group_id,
        "recordAvailable": True,
        "pageCompleteness": "syncing" if read.pending else "complete",
        "memberNames": names,
    }


def _unread_item(app: Any, cid: str, personal: ViewerState) -> dict[str, Any]:
    read = read_for_member(app, cid, personal.viewer)
    position = personal.read_through(cid)
    last_read = position[1] or None
    if read.projected_joins is not None and not any(row.order == position for row in read.entries):
        if position in read.left_out:
            last_read = next((row.entry_id for row in reversed(read.entries) if row.order <= position), None)
        else:
            position, last_read = (-1, ""), None
    unread = [entry for entry in read.entries if entry.system is None
              and entry.sender != personal.viewer and entry.order > position]
    latest = next((entry for entry in reversed(read.entries) if entry.system is None), None)
    preview = None
    if latest is not None:
        content = interaction_content(latest, read.overlays)
        names = _names(read.root_entries or read.entries)
        if read.projected_joins is not None and (author := read.state.member(latest.sender)):
            names[latest.sender] = author.display_name or author.member_id
        preview = {"messageId": latest.entry_id, "fromDisplayName": names.get(latest.sender, latest.sender),
                   "excerpt": content["message"][:280], "bodyOmitted": latest.body_omitted is not None}
    return {"conversationId": cid, "unreadCount": len(unread),
            "lastReadMessageId": last_read, "preview": preview}


def group_read_state(app: Any, method: str, params: dict[str, Any], trusted_origin: str | None) -> dict[str, Any]:
    """Use the same per-viewer, per-conversation watermark as feed.blocks.read."""
    viewer = caller_member_id(app, method, params, trusted_origin)
    log = group_log(app)

    def resolve() -> tuple[Any, str]:
        placement = app._conversation_placement
        space = placement.write_space(conversation_authority(app))
        if not space:
            raise _unavailable()
        return placement.fs(), space

    personal = PersonalState(resolve)
    try:
        if method == "conversations.unread.list":
            if viewer is None:
                return {"items": []}
            snapshot = personal.read(viewer)
            ids = params["conversationIds"] if "conversationIds" in params else log.groups()
            items = []
            for cid in dict.fromkeys(ids):
                try:
                    items.append(_unread_item(app, cid, snapshot))
                except DaemonRequestError as error:
                    if error.code in (ipc_errors.CONVERSATION_NOT_MEMBER, ipc_errors.CONVERSATION_NOT_FOUND):
                        continue
                    raise
            return {"items": items}

        cid, mid = params["conversationId"], params["throughMessageId"]
        if viewer is None:
            raise _not_member(cid)

        def eligible() -> list[tuple[str, str, int]]:
            for entry in read_for_member(app, cid, viewer).entries:
                if entry.entry_id == mid:
                    return [(cid, mid, entry.created_at_ms)]
            raise DaemonRequestError(ipc_errors.MESSAGE_NOT_IN_CONVERSATION,
                                     "the message does not belong to this conversation",
                                     {"conversationId": cid, "messageId": mid})

        personal.mark_read(viewer, eligible)
        with after_save():
            result = _unread_item(app, cid, personal.read(viewer))
            del result["preview"]
        return result
    except (StorageError, RecordUnavailable, OSError) as error:
        if method == "conversations.read.mark":
            raise write_refused(error, _unavailable()) from None
        raise _unavailable() from error


__all__ = ["group_history", "group_read_state"]
