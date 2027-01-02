"""The group conversation request handlers (slice GC2).

Decision notes (group chat design draft §3.1-§3.3, owner decisions §10,
brief GC2):

- The document is the group log in the owner's chat space, through
  ``OwnerHomeGroupPlacement`` over the conversation placement the recorder
  composition leaves on the application, keyed by the same authority the
  conversation reads use; the writer is this daemon's node id.  No
  placement, or a document that cannot be read or written now, is
  ``DAEMON_UNAVAILABLE``, never ``CONVERSATION_NOT_FOUND``.
- A root group exists when its document folds to a ``created`` entry.
  Each associated conversation stores only its link, title and creation
  metadata alongside its own messages. Only the root accepts member changes.
- Every answer is the fold of the document read back after the write, not
  of the entries this call built.
- Ids: ``create`` mints the group id from the owner and the
  ``idempotencyKey``, so a replay names the same group and answers it as it
  is now without writing.  An add or remove derives its entry id from the
  group, the method, the caller and the key; when the document already
  holds that entry the call is a replay and answers the current members
  with that ``entryId``, even after later changes (a replayed add never
  re-adds a member removed since). Only the agent's own leave is replayed
  before checking membership. Manual changes require current authority
  and the original target even when they did not change the list.
- Ordering: the fold orders entries by ``(createdAtMs, entryId)``, so each
  entry a call writes is stamped one millisecond after the newest entry it
  read or wrote before it.  The members of one ``create`` therefore join in
  the order given, after the ``created`` entry, even at a frozen clock.
- Who may: ``create`` and managing other members need the owner (a
  manager); an agent may remove itself (leave); a manager, the owner, never
  leaves and is never removed (``INVALID_ARGUMENT``); a caller that is not a
  current member is ``CONVERSATION_NOT_MEMBER``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
import time
import uuid
from typing import Any

from mobe.core.app.composition.conversations.placement import OwnerHomeGroupPlacement
from mobe.core.domain.messaging.conversations import RecordUnavailable
from mobe.core.domain.messaging.conversations.groups import (
    CLASS_SYSTEM,
    EVENT_CREATED,
    EVENT_MEMBER_ADDED,
    EVENT_MEMBER_LEFT,
    EVENT_MEMBER_REMOVED,
    GroupEntry,
    GroupLog,
    GroupMember,
    GroupRead,
    GroupState,
    SystemEvent,
    fold_group,
)
from mobe.core.domain.messaging.interface import (
    BlockOverlays,
    EMPTY_OVERLAYS,
    MemberCheck,
    after_save,
    effective_can_publish,
    unknown_commit_state,
)
from mobe.kernel import DaemonRequestError, ipc_errors, message_limits, mint_group_id

from ...subscription import notify_history
from ..history import conversation_authority
from .members import Candidate, caller_member_id, owner_candidate, owner_member_id, resolve_member

_ENTRY_NAMESPACE = uuid.UUID("6b1f3c58-2f0e-5d6a-9c41-3e8d7a0b5c21")


def group_log(app: Any, *, local_only: bool = False) -> GroupLog:
    """The group log of this daemon's owner; ``DAEMON_UNAVAILABLE`` without a placement."""

    homes = getattr(app, "_conversation_placement", None)
    if homes is None:
        raise _unavailable()
    placement = OwnerHomeGroupPlacement(homes, conversation_authority(app))
    on_commit = partial(notify_history, app)
    exchange = getattr(getattr(app, "_direct_messages", None), "groups", None)
    if not local_only and exchange is not None:
        from .remote.exchange import SharedLog

        return SharedLog(placement, exchange, on_commit=on_commit)
    return GroupLog(placement=placement, on_commit=on_commit)


def _writer(app: Any) -> str:
    return str(getattr(app, "node_id", "") or "local")


def _unavailable() -> DaemonRequestError:
    return ipc_errors.DaemonUnavailableError(
        "the group document cannot be read or written now; retry the same call"
    )


def write_refused(error: Exception, unavailable: DaemonRequestError) -> DaemonRequestError:
    """The answer to a failed document write: an unknown outcome is never an ordinary failure."""

    state = unknown_commit_state(error)
    if state is None:
        return unavailable
    return ipc_errors.SubmitOutcomeUnknownError(
        "the write may or may not be saved; read the conversation before writing again",
        {"commitState": state},
    )


def _read(log: GroupLog, group_id: str) -> GroupRead:
    try:
        return log.read_status(group_id)
    except RecordUnavailable:
        raise _unavailable() from None


def _write_read(
    log: GroupLog, group_id: str, entries: list[GroupEntry], *, feed_block_id: str | None = None,
    complete: bool = False,
) -> GroupRead:
    """Append, then read the group back; an answer built from the group's state needs ``complete``."""

    try:
        log.append(group_id, entries, feed_block_id=feed_block_id)
        with after_save():
            read = log.read_status(group_id)
            if complete and read.pending:
                raise RecordUnavailable(ipc_errors.ORGFS_CONTENT_PENDING)
            return read
    except RecordUnavailable as error:
        raise write_refused(error, _unavailable()) from None


def _existing_read(log: GroupLog, group_id: str, *, complete: bool = False) -> tuple[GroupRead, GroupState]:
    read = _read(log, group_id)
    if complete and read.pending:
        raise _unavailable()
    state = read.state
    if state.created_by is None:
        raise DaemonRequestError(
            ipc_errors.CONVERSATION_NOT_FOUND, "no such group conversation",
            {"conversationId": group_id},
        )
    return read, state


def read_for_member(app: Any, cid: str, viewer: str | None) -> GroupRead:
    read = _member_read(app, cid, viewer, complete=True)[0]
    return read.for_member(viewer)


def read_group_for_blocks(app: Any, group_id: str) -> tuple[GroupRead, GroupState]:
    """Return a complete group and its membership for block operations."""

    read, state = _existing_read(group_log(app), group_id, complete=True)
    return replace(read, entries=read.timeline), state


def _not_member(group_id: str, *, reason: str | None = None) -> DaemonRequestError:
    data = {"conversationId": group_id}
    if reason is not None:
        data["reason"] = reason
    return DaemonRequestError(
        ipc_errors.CONVERSATION_NOT_MEMBER, "the caller is not a member of this group", data,
    )


def _removal_reason(app: Any, read: GroupRead, viewer: str | None) -> str | None:
    if viewer != owner_member_id(app):
        return None
    entry_id = dict(read.state.departures).get(viewer)
    entry = next((row for row in read.timeline if row.entry_id == entry_id), None)
    if entry is not None and entry.system and entry.system.event == EVENT_MEMBER_REMOVED:
        return "removed"
    return None


def _viewer_read(app: Any, log: GroupLog, cid: str, viewer: str | None, *, complete: bool = False):
    """Read a group; a removed account is told so when its copy is already gone."""

    from .remote.removal import is_removed

    publications = getattr(getattr(log, "exchange", None), "publications", None)
    try:
        for _ in range(2):
            read, state = _existing_read(log, cid, complete=complete)
            if not read.permits_reader(viewer):
                raise _not_member(cid, reason=_removal_reason(app, read, viewer))
            if read.projected_joins is None or publications is None:
                return read, state
            current = publications.for_reader(cid, read, viewer)
            if current is not None:
                return current, state
        raise _unavailable()
    except DaemonRequestError as error:
        if error.code != ipc_errors.CONVERSATION_NOT_FOUND or viewer != owner_member_id(app):
            raise
        try:
            marked = is_removed(app, cid)
        except RecordUnavailable:
            raise _unavailable() from None
        if not marked:
            raise
        raise _not_member(cid, reason="removed") from None


def _member_read(app: Any, cid: str, viewer: str | None, *, complete: bool = False):
    read, state = _viewer_read(app, group_log(app), cid, viewer, complete=complete)
    member = None if viewer is None else state.member(viewer, pending=read.pending)
    if member is None:
        raise _not_member(cid, reason=_removal_reason(app, read, viewer))
    return read, state, member


def _not_authorized() -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.CALLER_NOT_AUTHORIZED,
        "only the owner creates groups and manages their members",
    )


def _invalid(message: str) -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.INVALID_ARGUMENT, message)


def _entry_id(*parts: str) -> str:
    return str(uuid.uuid5(_ENTRY_NAMESPACE, "\0".join(parts)))


def _stamp(entries: tuple[GroupEntry, ...]) -> int:
    now = time.time_ns() // 1_000_000
    return max(now, max((entry.created_at_ms + 1 for entry in entries), default=now))


def _member(candidate: Candidate, *, at: int, added_by: str, manager: bool = False) -> GroupMember:
    return GroupMember(
        member_id=candidate.member_id,
        kind=candidate.kind,
        display_name=candidate.display_name,
        manager=manager,
        joined_at_ms=at,
        added_by=added_by,
        address=candidate.address,
    )


def _system(writer: str, group_id: str, entry_id: str, author: str, at: int,
            event: SystemEvent) -> GroupEntry:
    return GroupEntry(
        entry_id=entry_id,
        conversation_id=group_id,
        message_class=CLASS_SYSTEM,
        sender=author,
        created_at_ms=at,
        recorded_at_ms=at,
        writer=writer,
        system=event,
    )


def _member_json(member: GroupMember, overlays: BlockOverlays) -> dict[str, Any]:
    return {
        **member.to_json(),
        "canPublish": effective_can_publish(
            member.member_id,
            is_owner=member.manager,
            joined_at_ms=member.joined_at_ms,
            overlays=overlays,
        ),
    }


def _group_json(
    group_id: str, state: GroupState, overlays: BlockOverlays = EMPTY_OVERLAYS
) -> dict[str, Any]:
    return {
        "ok": True,
        "conversationId": group_id,
        "groupId": group_id,
        "kind": "group",
        "title": state.title,
        "createdBy": state.created_by,
        "createdAtMs": state.created_at_ms,
        "members": [_member_json(member, overlays) for member in state.members],
    }


def _members_json(
    group_id: str,
    state: GroupState,
    entry_id: str | None,
    overlays: BlockOverlays = EMPTY_OVERLAYS,
) -> dict[str, Any]:
    return {
        "ok": True,
        "conversationId": group_id,
        "members": [_member_json(member, overlays) for member in state.members],
        "entryId": entry_id,
    }


def _check_candidate(candidate: Candidate) -> None:
    """The member record about to be written must be within the shared length limit."""

    message_limits.check_lengths(
        ids={"memberId": candidate.member_id, "address": candidate.address},
        names={"displayName": candidate.display_name},
    )


def create_group(app: Any, params: dict[str, Any], *, trusted_origin: str | None) -> dict[str, Any]:
    """``conversations.create``: the owner's new group, or the one its key made before."""

    caller = caller_member_id(app, "conversations.create", params, trusted_origin)
    owner = owner_member_id(app)
    if caller != owner:
        raise _not_authorized()
    title = str(params["title"]).strip()
    if not title:
        raise _invalid("a group needs a non-empty title")
    message_limits.check_lengths(
        ids={"members": params["members"], "idempotencyKey": params["idempotencyKey"]},
        names={"title": title},
    )
    log = group_log(app)
    group_id = mint_group_id(f"{owner}\0{params['idempotencyKey']}".encode())
    read = _read(log, group_id)
    entries = read.entries
    state = fold_group(entries)
    if state.created_by is not None:
        if read.group_id:
            raise _invalid("this id already belongs to an associated conversation")
        return _group_json(group_id, state, read.overlays)
    candidates = [owner_candidate(app)]
    _check_candidate(candidates[0])
    for reference in params["members"]:
        candidate = resolve_member(app, str(reference))
        if any(known.member_id == candidate.member_id for known in candidates):
            raise _invalid(f"{reference!r} names a member twice (the owner is always a member)")
        _check_candidate(candidate)
        candidates.append(candidate)
    at = _stamp(entries)
    written = [
        _system(_writer(app), group_id, _entry_id(group_id, "create", "0"), owner, at,
                SystemEvent(EVENT_CREATED, owner,
                            _member(candidates[0], at=at, added_by=owner, manager=True), title)),
    ]
    for index, candidate in enumerate(candidates[1:], start=1):
        joined = at + index
        written.append(_system(
            _writer(app), group_id, _entry_id(group_id, "create", str(index)), owner, joined,
            SystemEvent(EVENT_MEMBER_ADDED, candidate.member_id,
                        _member(candidate, at=joined, added_by=owner)),
        ))
    after = _write_read(log, group_id, written, complete=True)
    return _group_json(group_id, after.state, after.overlays)


def within_group(app: Any, params: dict[str, Any], *, method: str, trusted_origin: str | None) -> dict[str, Any]:
    """A groupId always denotes the original conversation, including for retries."""
    caller = caller_member_id(app, method, params, trusted_origin)
    gid = params["groupId"]
    if method != "conversations.group.list":
        message_limits.check_lengths(
            ids={"groupId": gid, "idempotencyKey": params.get("idempotencyKey")},
            names={"title": params.get("title")},
        )
    log = group_log(app)
    root, state = _viewer_read(app, log, gid, caller, complete=True)
    if caller is None or state.member(caller) is None:
        raise _not_member(gid, reason=_removal_reason(app, root, caller))
    if root.group_id:
        raise _invalid("groupId must name the root conversation")
    if method == "conversations.group.list":
        def summary(cid: str, view: GroupState) -> dict[str, Any]:
            return {"groupId": gid, "conversationId": cid, "title": view.title,
                    "createdBy": view.created_by, "createdAtMs": view.created_at_ms}

        rows = [summary(gid, state)]
        try:
            for cid in log.groups():
                if cid == gid:
                    continue
                child = _read(log, cid)
                if child.pending:
                    raise _unavailable()
                if child.group_id == gid:
                    if child.state.member(caller) is None:
                        raise _not_member(gid)
                    rows.append(summary(cid, child.state))
        except RecordUnavailable:
            raise _unavailable() from None
        return {"ok": True, "groupId": gid, "conversations": rows}

    if caller != owner_member_id(app) or caller != state.created_by:
        raise _not_authorized()
    title = params["title"].strip()
    if not title:
        raise _invalid("a conversation needs a non-empty title")
    seed = _entry_id("conversations.group.create", gid, params["idempotencyKey"])
    cid = mint_group_id(seed.encode())
    child = _read(log, cid)
    if child.pending:
        raise _unavailable()
    if child.state.created_by is None:
        try:
            child = log.associate(cid, gid, title, caller, _stamp(root.entries))
        except RecordUnavailable as error:
            raise write_refused(error, _unavailable()) from None
    if child.pending:
        raise _unavailable()
    if child.group_id != gid or child.state.title != title:
        raise _invalid("idempotencyKey already names a different conversation")
    return {**_group_json(cid, child.state, child.overlays), "groupId": gid}


def get_group(app: Any, params: dict[str, Any], *, trusted_origin: str | None) -> dict[str, Any]:
    """``conversations.get``: the group as a current member sees it."""

    caller = caller_member_id(app, "conversations.get", params, trusted_origin)
    group_id = str(params["conversationId"])
    read, state, member = _member_read(app, group_id, caller)
    can_manage = member.manager and read.group_id is None and caller == state.created_by and _can_manage(app, read)
    return _detail(group_id, read, member, can_manage)


def _detail(group_id: str, read: GroupRead, member: GroupMember, can_manage: bool) -> dict[str, Any]:
    state = read.state
    return {**_group_json(group_id, state, read.overlays), "groupId": read.group_id or group_id,
            "self": member.member_id, "canManageMembers": can_manage}


def publication_changed(app: Any) -> None:
    """Schedule a shared root refresh after the local document commit."""
    exchange = getattr(group_log(app), "exchange", None)
    if exchange is not None:
        exchange.changed.set()


def has_remote_membership(app: Any, cid: str) -> bool:
    """A paired device may never fill in a guest group, including a past admission."""
    from .remote.leave import store

    exchange = getattr(group_log(app), "exchange", None)
    if exchange is not None and cid in exchange.current():
        return True
    if not getattr(app, "state_dir", None):
        return False
    try:
        with store.connection(app) as db:
            return store.fact(db, cid) is not None or store.get(db, cid) is not None
    except store.Unavailable:
        return True


def published_group(
    app: Any, params: dict[str, Any], *, trusted_origin: str | None, document_org: str | None,
) -> tuple[dict[str, Any], str | None, frozenset[str] | None]:
    """Read group details and the eligible recap IDs from one membership snapshot."""
    from .remote import seats

    caller = caller_member_id(app, "conversations.get", params, trusted_origin)
    cid = str(params["conversationId"])
    read, state, member = _member_read(app, cid, caller, complete=True)
    root = GroupRead(read.root_entries, read.pending, state=state) if read.group_id else read
    pinned = root.member_scope
    manager = member.manager and read.group_id is None and caller == state.created_by
    if pinned is None:
        return _detail(cid, read, member, manager and _can_manage(app, read)), document_org, None
    if read.projected_joins is not None:
        from .history import projected_history

        detail = _detail(cid, read, member, False)
        detail["remoteSource"] = "group"
        if not read.publication_origin or document_org not in (None, read.publication_origin[0]):
            return detail, None, frozenset()
        org, version = read.publication_origin
        detail["publicationVersion"] = version
        detail["entries"] = projected_history(read, member.member_id)
        return detail, org, frozenset(read.overlays.publishes)
    source = seats.publication_source(app, read, document_org)
    if source is None:
        return _detail(cid, read, member, False), None, frozenset()
    org, admission = source
    eligible = frozenset(
        row.entry_id for row in read.for_member(member.member_id).entries
        if row.kind == "recap" and row.recap_admission == admission
    )
    return _detail(cid, read, member, manager), org, eligible


def _commit_member(
    log: GroupLog, read: GroupRead, entry: GroupEntry, recheck: Callable[[GroupRead], None],
) -> dict[str, Any]:
    """Keep the first observed membership across a single confirmed version conflict."""
    group_id = entry.conversation_id
    try:
        try:
            log.append(group_id, [entry], member_snapshot=MemberCheck(read, read))
        except GroupLog.RetryMemberWrite:
            latest, _ = _existing_read(log, group_id, complete=True)
            recheck(latest)
            log.append(group_id, [entry], member_snapshot=MemberCheck(read, latest))
        with after_save():
            after = log.read_status(group_id)
            original = after.confirmed_change_id(entry)
            return _members_json(group_id, after.state, original, after.overlays)
    except GroupLog.MemberIdentityChanged as error:
        raise DaemonRequestError(ipc_errors.UNSUPPORTED_TARGET, str(error)) from None
    except GroupLog.MemberConflict as error:
        raise _invalid(str(error)) from None
    except RecordUnavailable as error:
        raise write_refused(error, _unavailable()) from None


def _can_manage(app: Any, read: GroupRead) -> bool:
    from .remote import seats

    try:
        return read.state.created_by == owner_member_id(app) and seats.can_manage(app, read)
    except RecordUnavailable:
        raise _unavailable() from None


def _require_management(app: Any, read: GroupRead) -> None:
    if not _can_manage(app, read):
        raise _not_authorized()


def _resolve_add(app: Any, read: GroupRead, reference: str) -> tuple[Candidate, str | None, str | None]:
    if reference.startswith("org/"):
        from .remote import seats

        candidate, route = seats.resolve(app, reference, read)
        scope = seats.scope(route)
        if any(entry.system and entry.system.scope not in (None, scope) for entry in read.entries):
            raise DaemonRequestError(ipc_errors.UNSUPPORTED_TARGET, "group belongs to a different organization")
        return candidate, scope, seats.binding(route)
    _require_management(app, read)
    return resolve_member(app, reference, adding=True), None, None


def add_member(app: Any, params: dict[str, Any], *, trusted_origin: str | None) -> dict[str, Any]:
    """``conversations.members.add``: the owner adds an agent; a current member is a no-op."""

    message_limits.check_lengths(
        ids={name: params.get(name) for name in ("conversationId", "member", "idempotencyKey")},
    )
    if str(params.get("member", "")).startswith("application:"):
        from .remote import authority

        return authority.execute(app, params, trusted_origin)
    caller = caller_member_id(app, "conversations.members.add", params, trusted_origin)
    group_id = str(params["conversationId"])
    log = group_log(app)
    read, state = _viewer_read(app, log, group_id, caller, complete=True)
    if read.group_id:
        raise _invalid("manage membership on the root groupId")
    entries = read.entries
    entry_id = _entry_id(group_id, "add", str(caller), str(params["idempotencyKey"]))
    member = None if caller is None else state.member(caller)
    if member is None:
        raise _not_member(group_id, reason=_removal_reason(app, read, caller))
    if not member.manager or caller != owner_member_id(app) or caller != state.created_by:
        raise _not_authorized()
    reference = str(params["member"])
    candidate, scope, seat = _resolve_add(app, read, reference)
    _check_candidate(candidate)

    def recheck(latest: GroupRead) -> None:
        current, org, binding = _resolve_add(app, latest, reference)
        if (current.member_id, current.address, org, binding) != (candidate.member_id, candidate.address, scope, seat):
            raise DaemonRequestError(ipc_errors.UNSUPPORTED_TARGET, "member identity has changed")

    at = _stamp(entries)
    added = _system(_writer(app), group_id, entry_id, member.member_id, at,
                    SystemEvent(EVENT_MEMBER_ADDED, candidate.member_id,
                                _member(candidate, at=at, added_by=member.member_id), scope=scope, seat=seat))
    return _commit_member(log, read, added, recheck)


def remove_member(app: Any, params: dict[str, Any], *, trusted_origin: str | None) -> dict[str, Any]:
    """``conversations.members.remove``: the owner removes a member, or an agent leaves."""

    caller = caller_member_id(app, "conversations.members.remove", params, trusted_origin)
    group_id = str(params["conversationId"])
    target = str(params["memberId"])
    message_limits.check_lengths(
        ids={name: params.get(name) for name in ("conversationId", "idempotencyKey")},
    )
    log = group_log(app)
    read, state = _viewer_read(app, log, group_id, caller, complete=True)
    if state.member(target) is None:
        message_limits.check_lengths(ids={"memberId": target})
    if read.group_id:
        raise _invalid("manage membership on the root groupId")
    entries = read.entries
    entry_id = _entry_id(group_id, "remove", str(caller), str(params["idempotencyKey"]))
    if target == caller and any(
        row.entry_id == entry_id and row.sender == caller and row.system
        and row.system.event == EVENT_MEMBER_LEFT and row.system.member_id == target
        for row in entries
    ):
        return _members_json(group_id, state, entry_id, read.overlays)
    member = None if caller is None else state.member(caller)
    if member is None:
        raise _not_member(group_id, reason=_removal_reason(app, read, caller))
    if target == member.member_id:
        if member.manager:
            raise _invalid("the owner cannot leave a group")
        event = SystemEvent(EVENT_MEMBER_LEFT, target)
    else:
        if not member.manager or caller != state.created_by:
            raise _not_authorized()
        _require_management(app, read)
        removed = state.member(target)
        if removed and removed.manager:
            raise _invalid("a manager is never removed from a group")
        event = SystemEvent(EVENT_MEMBER_REMOVED, target)
    entry = _system(_writer(app), group_id, entry_id, member.member_id, _stamp(entries), event)
    if event.event == EVENT_MEMBER_REMOVED:
        return _commit_member(log, read, entry, partial(_require_management, app))
    after = _write_read(log, group_id, [entry], complete=True)
    return _members_json(group_id, after.state, entry_id, after.overlays)


def fold_group_values(
    group_id: str, values: Mapping[str, str], base_entries: tuple[GroupEntry, ...], *, app: Any
) -> tuple[tuple[GroupEntry, ...], GroupState]:
    """Refresh child membership inside each serialized block commit attempt."""

    root_id = next((row.conversation_id for row in base_entries if row.conversation_id != group_id), None)
    if root_id is not None:
        root = _read(group_log(app), root_id)
        if root.pending or root.group_id or root.state.created_by is None:
            raise _unavailable()
        local = tuple(row for row in base_entries if row.conversation_id == group_id)
        base_entries = local + tuple(row for row in root.entries if row.system)

    merged: dict[str, GroupEntry] = {entry.entry_id: entry for entry in base_entries}
    for key, raw in values.items():
        entry = GroupEntry.from_line(raw)
        if entry is not None and entry.entry_id == key and entry.conversation_id == group_id:
            merged[key] = entry
    entries = tuple(merged.values())
    return entries, root.state if root_id is not None else fold_group(entries)


__all__ = ["add_member", "create_group", "fold_group_values", "get_group", "group_log", "read_group_for_blocks", "remove_member", "within_group", "write_refused"]
