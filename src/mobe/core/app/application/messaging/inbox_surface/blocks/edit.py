"""Author-only block editing for external IPC and internal session plugins.

Decision notes (feed/recap Slice 3, #746 §2 & §3, 2026-12-13):
- ``conversations.block.edit`` and internal ``edit_own_block_as_agent`` share
  the same membership, existence, author-only and recap-tag validation path.
- Only the original block author may edit; even the conversation owner is
  refused with ``CALLER_NOT_AUTHORIZED`` when editing another member's block.
- Optional ``plugin_name`` / ``plugin_cursor`` metadata is accepted only by
  ``edit_own_block_as_agent`` and stored on ``edit:<blockId>``; external API
  responses and history projections never accept or expose those fields.
"""

from __future__ import annotations

import time
from typing import Any

from mobe.core.domain.messaging.interface import (
    BlockEdit,
    BlockOverlays,
    edit_key,
    merge_overlays,
    parse_block_overlays,
    tags_for,
)
from mobe.kernel import DaemonRequestError, ipc_errors, is_group_id_segment, parse_agent_uri

from ..groups.requests import fold_group_values
from .policy import (
    caller_principal,
    load_member_block,
    mutate_overlay,
    not_authorized,
    not_member,
    principal_for_address,
    read_overlays,
    require_conversation_id,
    require_non_empty,
    require_overlay_size,
)


def _validate_message(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "message must be 1-4000 non-whitespace characters")
    return value


def _validate_tags(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "tags must be a list of strings")
    try:
        return tags_for("recap", list(value))
    except ValueError as error:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, str(error)) from None


def _validate_plugin_field(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, f"{field} must be a non-empty string")
    return value


def _perform_edit(
    app: Any, *, caller_subject: str, caller_id: str | None, conversation_id: str, block_id: str,
    has_message: bool, raw_message: object, has_tags: bool, raw_tags: object,
    plugin_name: str | None = None, plugin_cursor: str | None = None,
) -> dict[str, Any]:
    if not has_message and not has_tags:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "at least one of message or tags is required")
    message = _validate_message(raw_message) if has_message else None
    tags = _validate_tags(raw_tags) if has_tags else None
    ctx = load_member_block(app, conversation_id, block_id, caller_subject=caller_subject, caller_id=caller_id)
    block = ctx.block
    if block.author_id != caller_id:
        raise not_authorized("only the original author may edit this block")
    if block.redacted or block.body_omitted is not None:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT, "redacted or body-omitted blocks cannot be edited"
        )
    if has_tags and block.kind != "recap":
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "tags are only valid for recap blocks")

    is_group = is_group_id_segment(conversation_id)
    chosen: list[BlockEdit | None] = [None]

    def make_change(other_overlays: BlockOverlays):
        def apply_edit(values: dict[str, str]) -> None:
            chosen[0] = None
            if is_group:
                live_entries, live_state = fold_group_values(conversation_id, values, ctx.group_entries)
                if live_state.member(str(caller_id)) is None:
                    raise not_member(conversation_id)
                live_entry = next(
                    (e for e in live_entries if e.entry_id == block_id and e.system is None), None
                )
                if live_entry is not None and live_entry.body_omitted is not None:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT, "redacted or body-omitted blocks cannot be edited"
                    )
            live_overlays = merge_overlays((other_overlays, parse_block_overlays(values)))
            prev = live_overlays.edits.get(block_id)
            now_ms = time.time_ns() // 1_000_000
            edited_at_ms = max(now_ms, (prev.edited_at_ms + 1) if prev is not None else block.created_at_ms)
            final_msg = message if message is not None else (prev.message if prev else block.base_message)
            final_tags = (
                (tags if tags is not None else (prev.tags if prev and prev.tags is not None else block.base_tags))
                if block.kind == "recap"
                else None
            )
            edit = BlockEdit(
                block_id, str(caller_id), final_msg, edited_at_ms, final_tags,
                plugin_name if plugin_name is not None else (prev.plugin_name if prev else None),
                plugin_cursor if plugin_cursor is not None else (prev.plugin_cursor if prev else None),
            )
            wire = edit.to_wire()
            require_overlay_size(wire)
            values[edit_key(block_id)] = wire
            chosen[0] = edit

        return apply_edit

    mutate_overlay(app, conversation_id, make_change)
    edit = chosen[0]
    assert edit is not None
    result: dict[str, Any] = {
        "conversationId": conversation_id, "blockId": block_id,
        "kind": block.kind, "message": edit.message, "editedAtMs": edit.edited_at_ms,
    }
    if block.kind == "recap":
        result["tags"] = list(edit.tags or ())
    return result


def edit_block(app: Any, params: dict[str, Any], *, trusted_origin: str | None) -> dict[str, Any]:
    """``conversations.block.edit``: author-only edit of an ordinary message or recap block."""

    caller_subject, caller_id = caller_principal(app, "conversations.block.edit", params, trusted_origin)
    return _perform_edit(
        app, caller_subject=caller_subject, caller_id=caller_id,
        conversation_id=require_conversation_id(params.get("conversationId")),
        block_id=require_non_empty(params.get("blockId"), "blockId"),
        has_message="message" in params and params["message"] is not None, raw_message=params.get("message"),
        has_tags="tags" in params and params["tags"] is not None, raw_tags=params.get("tags"),
    )


def edit_own_block_as_agent(
    app: Any, *, agent_uri: str, conversation_id: str, block_id: str,
    message: str | None = None, tags: list[str] | tuple[str, ...] | None = None,
    plugin_name: str | None = None, plugin_cursor: str | None = None,
) -> dict[str, Any]:
    """Internal own-block edit port for session plugins acting as an authenticated agent."""

    if not isinstance(agent_uri, str) or parse_agent_uri(agent_uri) is None:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "agent_uri must be a canonical agent URI")
    return _perform_edit(
        app, caller_subject=agent_uri, caller_id=principal_for_address(app, agent_uri),
        conversation_id=require_conversation_id(conversation_id),
        block_id=require_non_empty(block_id, "blockId"),
        has_message=message is not None, raw_message=message,
        has_tags=tags is not None, raw_tags=tags,
        plugin_name=_validate_plugin_field(plugin_name, "plugin_name"),
        plugin_cursor=_validate_plugin_field(plugin_cursor, "plugin_cursor"),
    )


def read_block_edits(app: Any, *, conversation_id: str) -> dict[str, BlockEdit]:
    """Read all stored ``BlockEdit`` overlays for *conversation_id*."""

    return dict(read_overlays(app, require_conversation_id(conversation_id)).edits)


def read_block_edit(app: Any, *, conversation_id: str, block_id: str) -> BlockEdit | None:
    """Read the latest stored ``BlockEdit`` overlay (including internal plugin metadata)."""

    return read_block_edits(app, conversation_id=conversation_id).get(require_non_empty(block_id, "blockId"))


__all__ = ["edit_block", "edit_own_block_as_agent", "read_block_edit", "read_block_edits"]
