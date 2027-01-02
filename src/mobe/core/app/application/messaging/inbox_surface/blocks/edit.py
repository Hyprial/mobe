"""Author-only edits. The daemon resolves the caller from the authenticated request."""

from __future__ import annotations

import time
from typing import Any

from mobe.core.app.session_plugins import SessionBlockPermissionError, TurnCompletion, require_active_turn
from mobe.core.domain.messaging.interface import (
    BlockCoverage,
    BlockEdit,
    BlockOverlays,
    edit_key,
    merge_overlays,
    parse_block_overlays,
    stable_agent_block_id,
    tags_for,
)
from mobe.kernel import DaemonRequestError, ipc_errors, is_group_id_segment

from ..groups import fold_group_values
from ..shared_files import edit_in_file
from .policy import (
    caller_principal,
    load_member_block,
    mutate_overlay,
    not_authorized,
    not_member,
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


def edit_block(app: Any, params: dict[str, Any], *, trusted_origin: str | None) -> dict[str, Any]:
    """Edit an existing block as the authenticated posting principal."""

    if getattr(app, "_conversation_files", None) is not None and params.get("tags") is None:
        subject, _ = caller_principal(app, "conversations.block.edit", params, trusted_origin)
        filed = edit_in_file(
            app, subject, require_conversation_id(params.get("conversationId")),
            require_non_empty(params.get("blockId"), "blockId"), _validate_message(params.get("message")),
        )
        if filed is not None:
            return filed
    return _edit(app, params, trusted_origin=trusted_origin)


def edit_own_block_as_agent(
    app: Any, *, binding: TurnCompletion, block_id: str, message: str,
    tags: tuple[str, ...] | None = None, plugin_name: str | None = None,
    covered_cursor: str | None = None,
) -> dict[str, Any]:
    """Only the host-dispatched turn supplies the posting principal and conversation."""

    require_active_turn(binding)
    _, author = caller_principal(app, "message.send", {"from": binding.agent_id}, "daemon")
    if not author or not plugin_name or block_id != stable_agent_block_id(binding.conversation_id, author, plugin_name):
        raise SessionBlockPermissionError("invalid plugin block identity")
    params = {
        "from": binding.agent_id, "conversationId": binding.conversation_id, "blockId": block_id,
        "message": message, "tags": tags,
    }
    return _edit(app, params, trusted_origin="daemon", plugin_name=plugin_name, covered_cursor=covered_cursor)


def mark_session_block(
    app: Any, *, binding: TurnCompletion, block_id: str, kind: str, plugin_name: str,
    covered_cursor: str | None,
) -> None:
    """Attach coverage metadata only to the current agent's own newly posted block."""

    require_active_turn(binding)
    conversation_id = binding.conversation_id
    agent_id, author = caller_principal(app, "message.send", {"from": binding.agent_id}, "daemon")
    if not author or block_id != stable_agent_block_id(conversation_id, author, plugin_name):
        raise SessionBlockPermissionError("invalid plugin block identity")
    marker = BlockCoverage(block_id, author, plugin_name, covered_cursor).to_wire()
    require_overlay_size(marker)
    ctx = load_member_block(
        app, conversation_id, block_id, caller_subject=agent_id, caller_id=author,
    )
    if ctx.block.author_id != author or ctx.block.kind != kind:
        raise SessionBlockPermissionError("recap does not belong to the posting agent")

    def mark(values: dict[str, str]) -> None:
        if is_group_id_segment(conversation_id):
            _, state = fold_group_values(conversation_id, values, ctx.group_entries, app=app)
            if state.member(author) is None:
                raise SessionBlockPermissionError("the writer has left the conversation")
        values.setdefault(edit_key(block_id), marker)

    mutate_overlay(app, conversation_id, lambda _other: mark)


def _edit(
    app: Any, params: dict[str, Any], *, trusted_origin: str | None,
    plugin_name: str | None = None, covered_cursor: str | None = None,
) -> dict[str, Any]:
    caller_subject, caller_id = caller_principal(app, "conversations.block.edit", params, trusted_origin)
    conversation_id = require_conversation_id(params.get("conversationId"))
    block_id = require_non_empty(params.get("blockId"), "blockId")
    raw_message = params.get("message")
    raw_tags = params.get("tags")
    has_expected_edited_at = "expectedEditedAtMs" in params
    expected_edited_at = params.get("expectedEditedAtMs")
    if has_expected_edited_at and expected_edited_at is not None and (
        not isinstance(expected_edited_at, int) or isinstance(expected_edited_at, bool) or expected_edited_at < 0
    ):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "expectedEditedAtMs must be a non-negative integer or null")
    has_message = raw_message is not None
    has_tags = raw_tags is not None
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
                live_entries, live_state = fold_group_values(conversation_id, values, ctx.group_entries, app=app)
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
            publication = live_overlays.publishes.get(block_id)
            if publication is not None and publication.published:
                raise not_authorized("published recaps cannot be edited")
            prev = live_overlays.edits.get(block_id)
            current_edited_at = prev.edited_at_ms if prev is not None else None
            if has_expected_edited_at and current_edited_at != expected_edited_at:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "block changed since it was opened",
                )
            now_ms = time.time_ns() // 1_000_000
            edited_at_ms = max(now_ms, (prev.edited_at_ms + 1) if prev is not None else block.created_at_ms)
            final_msg = message if message is not None else (prev.message if prev else block.base_message)
            final_tags = (
                (tags if tags is not None else (prev.tags if prev and prev.tags is not None else block.base_tags))
                if block.kind == "recap"
                else None
            )
            coverage = live_overlays.coverage(block_id, str(caller_id))
            edit = BlockEdit(
                block_id, str(caller_id), final_msg, edited_at_ms, final_tags,
                plugin_name if plugin_name is not None else (coverage.plugin_name if coverage else None),
                covered_cursor if covered_cursor is not None else (coverage.covered_cursor if coverage else None),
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


def read_block_edits(app: Any, *, conversation_id: str) -> dict[str, BlockEdit]:
    """Read all stored ``BlockEdit`` overlays for *conversation_id*."""

    return dict(read_overlays(app, require_conversation_id(conversation_id)).edits)


def read_block_edit(app: Any, *, conversation_id: str, block_id: str) -> BlockEdit | None:
    """Read the latest stored ``BlockEdit`` overlay (including internal plugin metadata)."""

    return read_block_edits(app, conversation_id=conversation_id).get(require_non_empty(block_id, "blockId"))


__all__ = ["edit_block", "edit_own_block_as_agent", "mark_session_block", "read_block_edit", "read_block_edits"]
