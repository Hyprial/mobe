"""Shared conversation, member, block and overlay resolution for block policy.

Decision notes (feed/recap Slice 3, #746 §2 & §4, 2026-12-13):
- Group (``g.``) and direct (``c.``) conversations write independent overlay
  keys via ``update_blocks`` into ``conversations/<id>.blocks`` without
  rewriting base entries (preserving direct body-release digests).
- Direct loading reads the document first and merges pending caller queue rows.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from dataclasses import dataclass
from typing import Any

from mobe.core.domain.messaging.interface import (
    BlockOverlays,
    EMPTY_OVERLAYS,
    ENTRY_MAX_BYTES,
    RecordUnavailable,
    direct_metadata,
    merge_overlays,
    parse_block_overlays,
    read_blocks,
    thread_filtered,
    update_blocks,
)
from mobe.core.runtime.ports.interface import StorageError
from mobe.kernel import (
    DaemonRequestError,
    ipc_errors,
    is_group_id_segment,
    parse_agent_uri,
    parse_user_uri,
)

from ..groups.members import member_id_of, owner_member_id
from ..groups.requests import _existing_read, _unavailable, group_log
from ..history import HISTORY_READ_LIMIT_MAX, _conversation_authority, _thread_key
from ..history.records import _documents

_B32 = frozenset("abcdefghijklmnopqrstuvwxyz234567")


@dataclass(frozen=True, slots=True)
class ResolvedBlock:
    conversation_id: str
    block_id: str
    kind: str
    author_id: str | None
    base_message: str
    base_tags: tuple[str, ...]
    created_at_ms: int
    redacted: bool = False
    body_omitted: str | None = None


@dataclass(frozen=True, slots=True)
class MemberBlockContext:
    block: ResolvedBlock
    overlays: BlockOverlays
    is_owner: bool
    joined_at_ms: int
    is_human: bool
    group_state: Any = None
    group_entries: tuple[Any, ...] = ()


def require_conversation_id(value: object) -> str:
    is_direct = isinstance(value, str) and len(value) == 28 and value.startswith("c.") and set(value[2:]) <= _B32
    if not isinstance(value, str) or not (is_group_id_segment(value) or is_direct):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "conversationId must be a c. or g. id")
    return value


def require_non_empty(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, f"{field} must be a non-empty string")
    return value


def principal_for_address(app: Any, address: str) -> str | None:
    if resolved := member_id_of(app, address):
        return resolved
    if parse_agent_uri(address) is not None:
        try:
            agent = app.agents.get(address)
        except Exception:  # noqa: BLE001 - unresolvable agent address has no id
            agent = None
        if isinstance(aid := getattr(agent, "agent_id", None), str) and aid:
            return aid
    return None


def caller_principal(
    app: Any, method: str, params: dict[str, Any], trusted_origin: str | None
) -> tuple[str, str | None]:
    subject = str(app._history_caller(method, params, trusted_origin).subject)
    return subject, principal_for_address(app, subject)


def party_json(
    app: Any, member_id: str, *, group_state: Any = None, group_entries: tuple[Any, ...] = ()
) -> dict[str, str]:
    if group_state is not None:
        if member := group_state.member(member_id):
            return {"id": member.member_id, "kind": member.kind, "displayName": member.display_name or member.member_id}
        for entry in group_entries:
            if (rec := entry.system.member if entry.system is not None else None) and rec.member_id == member_id:
                return {"id": rec.member_id, "kind": rec.kind, "displayName": rec.display_name or rec.member_id}
    if member_id == owner_member_id(app):
        return {"id": member_id, "kind": "user", "displayName": str(app.owner) or member_id}
    if (user := parse_user_uri(member_id)) is not None:
        return {"id": member_id, "kind": "user", "displayName": user}
    try:
        agent = app.agents.get(member_id)
    except Exception:  # noqa: BLE001 - fall back to id when registry lookup fails
        agent = None
    display = str(getattr(agent, "display_name", None) or getattr(agent, "actor", None) or member_id) if agent else member_id
    return {"id": member_id, "kind": "agent", "displayName": display}


def not_member(conversation_id: str) -> DaemonRequestError:
    return DaemonRequestError(
        ipc_errors.CONVERSATION_NOT_MEMBER, "the caller is not a current member of this conversation",
        {"conversationId": conversation_id},
    )


def not_authorized(message: str) -> DaemonRequestError:
    return DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, message)


def require_overlay_size(value: str) -> None:
    if len(value.encode("utf-8")) > ENTRY_MAX_BYTES:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "block overlay exceeds size limit")


def mutate_overlay(
    app: Any,
    conversation_id: str,
    make_change: Callable[[BlockOverlays], Callable[[dict[str, str]], None]],
) -> None:
    """Run a pure ``update_blocks`` callback with other-space overlays merged."""

    homes = getattr(app, "_conversation_placement", None)
    if homes is None:
        raise _unavailable()
    authority = _conversation_authority(app)
    try:
        fs = homes.fs()
        space = homes.write_space(authority)
        if not space:
            raise _unavailable()
        other_sets = [
            parse_block_overlays(read_blocks(fs, other, conversation_id))
            for other in homes.read_spaces(fs, authority)
            if other != space
        ]
        other_overlays = merge_overlays(other_sets) if other_sets else EMPTY_OVERLAYS
        update_blocks(fs, space, conversation_id, make_change(other_overlays))
    except (RecordUnavailable, StorageError):
        raise _unavailable() from None


def read_overlays(app: Any, conversation_id: str) -> BlockOverlays:
    homes = getattr(app, "_conversation_placement", None)
    if homes is None:
        raise _unavailable()
    try:
        fs = homes.read_fs()
        sets = [
            parse_block_overlays(read_blocks(fs, space, conversation_id))
            for space in homes.read_spaces(fs, _conversation_authority(app))
        ]
        return merge_overlays(sets) if sets else EMPTY_OVERLAYS
    except (RecordUnavailable, StorageError):
        raise _unavailable() from None


def _direct_block(
    app: Any, conv_id: str, mid: str, sender: str, payload: bytes, at_ms: int,
    *, redacted: bool = False, body_omitted: str | None = None,
) -> ResolvedBlock:
    meta = direct_metadata(payload)
    try:
        parsed = json.loads(payload)
        text = parsed["message"] if isinstance(parsed, dict) and isinstance(parsed.get("message"), str) else payload.decode("utf-8", errors="replace")
    except (ValueError, UnicodeDecodeError):
        text = payload.decode("utf-8", errors="replace")
    return ResolvedBlock(
        conv_id, mid, "recap" if meta else "message", principal_for_address(app, sender),
        text, tuple(meta.get("tags", ())) if meta else (), at_ms,
        redacted=redacted, body_omitted=body_omitted,
    )


def _queue_rows_for_direct(app: Any, cell_id: str, caller_subject: str | None) -> tuple[Any, ...]:
    heads_fn, read_fn = getattr(app, "_conversation_heads", None), getattr(app, "_aliased_read", None)
    if not caller_subject or not callable(heads_fn) or not callable(read_fn):
        return ()
    try:
        head = next((item for item in heads_fn(caller_subject) if item.conversation_id == cell_id), None)
    except DaemonRequestError:
        return ()
    if head is None:
        return ()
    filtered = thread_filtered(
        read_fn(caller_subject, head.legacy_conversation_id),
        thread_id=head.thread_id, thread_key=_thread_key(app), batch=HISTORY_READ_LIMIT_MAX,
    )
    return tuple(filtered(limit=HISTORY_READ_LIMIT_MAX))


def load_direct(
    app: Any, cell_id: str, caller_subject: str | None
) -> tuple[frozenset[str], dict[str, ResolvedBlock], BlockOverlays]:
    try:
        read = _documents(app, _conversation_authority(app)).read_cell(cell_id)
    except (RecordUnavailable, StorageError):
        raise _unavailable() from None
    if read.pending:
        raise _unavailable()
    members: set[str] = set()
    blocks: dict[str, ResolvedBlock] = {}
    for entry in read.entries:
        members.update(p for ep in (entry.sender, entry.recipient) if (p := principal_for_address(app, ep)))
        blocks.setdefault(
            entry.message_id,
            _direct_block(
                app, cell_id, entry.message_id, entry.sender, entry.body, entry.created_at_ms,
                redacted=bool(entry.redacted), body_omitted=entry.body_omitted,
            ),
        )
    for row in _queue_rows_for_direct(app, cell_id, caller_subject):
        members.update(p for ep in (row.sender, row.recipient) if (p := principal_for_address(app, ep)))
        if row.message_id not in blocks:
            payload = row.payload if isinstance(row.payload, bytes) else str(row.payload).encode("utf-8")
            blocks[row.message_id] = _direct_block(app, cell_id, row.message_id, row.sender, payload, row.created_at_ms)
    if not blocks:
        raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_FOUND, "no readable conversation has this id", {"conversationId": cell_id})
    return frozenset(members), blocks, read.overlays


def load_member_block(
    app: Any, conversation_id: str, block_id: str, *, caller_subject: str, caller_id: str | None
) -> MemberBlockContext:
    """Verify conversation existence, current membership, and block existence."""

    if is_group_id_segment(conversation_id):
        read, state = _existing_read(group_log(app), conversation_id)
        if read.pending:
            raise _unavailable()
        member = None if caller_id is None else state.member(caller_id)
        if member is None:
            raise not_member(conversation_id)
        block = next(
            (
                ResolvedBlock(
                    conversation_id, e.entry_id, e.kind, e.sender,
                    e.body.decode("utf-8", errors="replace"), tuple(e.tags), e.created_at_ms,
                    redacted=e.body_omitted is not None, body_omitted=e.body_omitted,
                )
                for e in read.entries if e.entry_id == block_id and e.system is None
            ),
            None,
        )
        if block is None:
            raise DaemonRequestError(ipc_errors.BLOCK_NOT_FOUND, "this conversation has no block with this id", {"conversationId": conversation_id, "blockId": block_id})
        return MemberBlockContext(block, read.overlays, member.manager, member.joined_at_ms, member.kind == "user", state, read.entries)
    members, blocks, overlays = load_direct(app, conversation_id, caller_subject)
    if caller_id is None or caller_id not in members:
        raise not_member(conversation_id)
    if (block := blocks.get(block_id)) is None:
        raise DaemonRequestError(ipc_errors.BLOCK_NOT_FOUND, "this conversation has no block with this id", {"conversationId": conversation_id, "blockId": block_id})
    return MemberBlockContext(block, overlays, caller_id == owner_member_id(app), 0, parse_user_uri(caller_id) is not None)
