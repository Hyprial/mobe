"""Conversation publish whitelist and ``feed.blocks.publish`` handlers (Slice 3).

Decision notes (feed/recap Slice 3, #746 §4, 2026-12-13):
- ``conversations.members.publish.set`` is owner-only, target-value, without an
  idempotency key.  Each grant binds to the member's ``joinedAtMs`` (0 for
  direct conversations) so removing and re-adding a member resets ``canPublish``
  to false.  Revoking never unpublishes already published recap blocks.
- ``feed.blocks.publish`` toggles independent ``publish:<blockId>`` keys on recap
  blocks in both direct and group conversations: whitelisted humans may publish
  any member's recap; whitelisted agents may publish only their own; repeat
  publish is idempotent; authors, publishers and conversation owners may
  unpublish while still members even after ``canPublish`` is revoked.
"""

from __future__ import annotations

import time
from typing import Any

from mobe.core.domain.messaging.interface import (
    BlockPublish,
    PublishRight,
    effective_can_publish,
    publish_key,
    publish_right_key,
)
from mobe.kernel import DaemonRequestError, ipc_errors, is_group_id_segment

from ..groups.members import owner_member_id
from ..groups.requests import _existing_read, _unavailable, group_log
from .policy import (
    caller_principal,
    load_direct,
    load_member_block,
    not_authorized,
    not_member,
    party_json,
    require_conversation_id,
    require_non_empty,
    write_overlay,
)


def _require_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, f"{field} must be a boolean")
    return value


def set_member_publish(
    app: Any, params: dict[str, Any], *, trusted_origin: str | None
) -> dict[str, Any]:
    """``conversations.members.publish.set``: owner-managed publish whitelist toggle."""

    caller_subject, caller_id = caller_principal(app, "conversations.members.publish.set", params, trusted_origin)
    conversation_id = require_conversation_id(params.get("conversationId"))
    member_id = require_non_empty(params.get("memberId"), "memberId")
    can_publish = _require_bool(params.get("canPublish"), "canPublish")

    if is_group_id_segment(conversation_id):
        read, state = _existing_read(group_log(app), conversation_id)
        if read.pending:
            raise _unavailable()
        caller_member = None if caller_id is None else state.member(caller_id)
        if caller_member is None:
            raise not_member(conversation_id)
        if not caller_member.manager:
            raise not_authorized("only the conversation owner may manage publish permissions")
        target = state.member(member_id)
        if target is None:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "memberId is not a current member")
        joined_at_ms, overlays = target.joined_at_ms, read.overlays
    else:
        members, _blocks, overlays = load_direct(app, conversation_id, caller_subject)
        if caller_id != owner_member_id(app):
            if caller_id is None or caller_id not in members:
                raise not_member(conversation_id)
            raise not_authorized("only the conversation owner may manage publish permissions")
        if member_id not in members:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "memberId is not a current member")
        joined_at_ms = 0

    prev = overlays.publish_rights.get(member_id)
    now_ms = time.time_ns() // 1_000_000
    updated_at_ms = max(now_ms, (prev.updated_at_ms + 1) if prev is not None else now_ms)
    right = PublishRight(member_id, can_publish, joined_at_ms, updated_at_ms, str(caller_id))
    write_overlay(app, conversation_id, publish_right_key(member_id), right.to_wire())
    return {"conversationId": conversation_id, "memberId": member_id, "canPublish": can_publish}


def _publish_result(
    conversation_id: str, block_id: str, published: bool,
    published_by: dict[str, str] | None = None, published_at_ms: int | None = None,
) -> dict[str, Any]:
    return {
        "conversationId": conversation_id, "blockId": block_id, "published": published,
        "publishedBy": published_by, "publishedAtMs": published_at_ms,
    }


def publish_block(
    app: Any, params: dict[str, Any], *, trusted_origin: str | None
) -> dict[str, Any]:
    """``feed.blocks.publish``: publish or unpublish a recap block in a readable conversation."""

    caller_subject, caller_id = caller_principal(app, "feed.blocks.publish", params, trusted_origin)
    conversation_id = require_conversation_id(params.get("conversationId"))
    block_id = require_non_empty(params.get("blockId"), "blockId")
    published = _require_bool(params.get("published"), "published")

    ctx = load_member_block(app, conversation_id, block_id, caller_subject=caller_subject, caller_id=caller_id)
    if ctx.block.kind != "recap":
        raise DaemonRequestError(
            ipc_errors.BLOCK_NOT_PUBLISHABLE, "only recap blocks can be published to the feed",
            {"conversationId": conversation_id, "blockId": block_id},
        )
    current = ctx.overlays.publishes.get(block_id)
    currently_published = current is not None and current.published
    now_ms = time.time_ns() // 1_000_000
    updated_at_ms = max(now_ms, (current.updated_at_ms + 1) if current is not None else now_ms)

    if published:
        if not effective_can_publish(
            str(caller_id), is_owner=ctx.is_owner, joined_at_ms=ctx.joined_at_ms, overlays=ctx.overlays
        ):
            raise not_authorized("caller is not on this conversation's publish whitelist")
        if not ctx.is_human and ctx.block.author_id != caller_id:
            raise not_authorized("agents may only publish their own recap blocks")
        if currently_published and current and current.published_by and current.published_at_ms is not None:
            party = party_json(app, current.published_by, group_state=ctx.group_state, group_entries=ctx.group_entries)
            return _publish_result(conversation_id, block_id, True, party, current.published_at_ms)
        record = BlockPublish(block_id, True, str(caller_id), updated_at_ms, updated_at_ms)
        write_overlay(app, conversation_id, publish_key(block_id), record.to_wire())
        party = party_json(app, str(caller_id), group_state=ctx.group_state, group_entries=ctx.group_entries)
        return _publish_result(conversation_id, block_id, True, party, record.published_at_ms)

    if not (
        ctx.is_owner or caller_id == ctx.block.author_id
        or (currently_published and current is not None and current.published_by == caller_id)
    ):
        raise not_authorized("only the author, publisher or owner may unpublish this block")
    if not currently_published:
        return _publish_result(conversation_id, block_id, False)
    record = BlockPublish(block_id, False, None, None, updated_at_ms)
    write_overlay(app, conversation_id, publish_key(block_id), record.to_wire())
    return _publish_result(conversation_id, block_id, False)


__all__ = ["publish_block", "set_member_publish"]
