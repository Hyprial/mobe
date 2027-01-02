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

import hashlib
import json
import time
from typing import Any

import mobe.core.domain.messaging.interface as messaging_interface
from mobe.core.domain.messaging.interface import (
    BlockOverlays,
    BlockPublish,
    PublishRight,
    effective_can_publish,
    merge_overlays,
    parse_block_overlays,
)
from mobe.kernel import DaemonRequestError, ipc_errors, is_group_id_segment, parse_user_uri

from ..groups import fold_group_values, owner_member_id, read_group_for_blocks
from .policy import (
    caller_principal,
    load_direct,
    load_member_block,
    mutate_overlay,
    not_authorized,
    not_member,
    party_json,
    require_conversation_id,
    require_non_empty,
    require_overlay_size,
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

    is_group = is_group_id_segment(conversation_id)
    base_entries: tuple[Any, ...] = ()
    if is_group:
        read, state = read_group_for_blocks(app, conversation_id)
        base_entries = read.entries
        caller_member = None if caller_id is None or not read.permits_reader(caller_id) else state.member(caller_id)
        if caller_member is None:
            raise not_member(conversation_id)
        if not caller_member.manager:
            raise not_authorized("only the conversation owner may manage publish permissions")
        if state.member(member_id) is None:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "memberId is not a current member")
    else:
        members, _blocks, _overlays = load_direct(app, conversation_id, caller_subject)
        if caller_id is None or caller_id not in members:
            raise not_member(conversation_id)
        if caller_id != owner_member_id(app):
            raise not_authorized("only the conversation owner may manage publish permissions")
        if member_id not in members:
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "memberId is not a current member")

    def make_change(other_overlays: BlockOverlays):
        def apply_right(values: dict[str, str]) -> None:
            if is_group:
                _live_entries, live_state = fold_group_values(conversation_id, values, base_entries, app=app)
                live_caller = live_state.member(str(caller_id))
                if live_caller is None:
                    raise not_member(conversation_id)
                if not live_caller.manager:
                    raise not_authorized("only the conversation owner may manage publish permissions")
                live_target = live_state.member(member_id)
                if live_target is None:
                    raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "memberId is not a current member")
                joined_at_ms = live_target.joined_at_ms
            else:
                joined_at_ms = 0
            live_overlays = merge_overlays((other_overlays, parse_block_overlays(values)))
            prev = live_overlays.publish_rights.get(member_id)
            now_ms = time.time_ns() // 1_000_000
            updated_at_ms = max(now_ms, (prev.updated_at_ms + 1) if prev is not None else now_ms)
            right = PublishRight(member_id, can_publish, joined_at_ms, updated_at_ms, str(caller_id))
            wire = right.to_wire()
            require_overlay_size(wire)
            values[messaging_interface.publish_right_key(member_id)] = wire

        return apply_right

    mutate_overlay(app, conversation_id, make_change)
    return {"conversationId": conversation_id, "memberId": member_id, "canPublish": can_publish}


def _publish_result(
    conversation_id: str, block_id: str, published: bool,
    published_by: dict[str, str] | None = None, published_at_ms: int | None = None,
    published_version_ms: int | None = None,
    operation_confirmed: bool | None = None,
) -> dict[str, Any]:
    result = {
        "conversationId": conversation_id, "blockId": block_id, "published": published,
        "publishedBy": published_by, "publishedAtMs": published_at_ms,
        "publishedVersionMs": published_version_ms,
    }
    if operation_confirmed is not None:
        result["operationConfirmed"] = operation_confirmed
    return result


def _content_digest(message: str, tags: object) -> tuple[str, str]:
    message_digest = hashlib.sha256(message.encode("utf-8")).hexdigest()
    tags_digest = hashlib.sha256(json.dumps(list(tags or ()), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return message_digest, tags_digest


def publish_block(
    app: Any, params: dict[str, Any], *, trusted_origin: str | None
) -> dict[str, Any]:
    """``feed.blocks.publish``: publish or unpublish a recap block in a readable conversation."""

    caller_subject, caller_id = caller_principal(app, "feed.blocks.publish", params, trusted_origin)
    conversation_id = require_conversation_id(params.get("conversationId"))
    block_id = require_non_empty(params.get("blockId"), "blockId")
    published = _require_bool(params.get("published"), "published")
    expected_message = params.get("expectedMessage")
    expected_tags = params.get("expectedTags")
    expected_edited_at = params.get("expectedEditedAtMs")
    has_expected_edited_at = "expectedEditedAtMs" in params
    expected_published_at = params.get("expectedPublishedAtMs")
    has_expected_published_at = "expectedPublishedAtMs" in params
    expected_published_version = params.get("expectedPublishedVersionMs")
    has_expected_published_version = "expectedPublishedVersionMs" in params
    expected_operation_key = params.get("expectedOperationKey")
    publication_operation_key = params.get("publicationOperationKey")
    confirm_only = params.get("confirmOnly", False)
    if publication_operation_key is not None and (not isinstance(publication_operation_key, str) or not publication_operation_key.strip()):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "publicationOperationKey must be a non-empty string")
    if not isinstance(confirm_only, bool):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "confirmOnly must be a boolean")
    if confirm_only and publication_operation_key is None:
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "confirmOnly requires publicationOperationKey",
            {"reason": "publish-operation-unavailable", "field": "operationKey"},
        )

    ctx = load_member_block(app, conversation_id, block_id, caller_subject=caller_subject, caller_id=caller_id)
    if ctx.block.kind != "recap":
        raise DaemonRequestError(
            ipc_errors.BLOCK_NOT_PUBLISHABLE, "only recap blocks can be published to the feed",
            {"conversationId": conversation_id, "blockId": block_id},
        )
    is_group = is_group_id_segment(conversation_id)
    outcome: list[BlockPublish | None] = [None]
    operation_result: list[BlockPublish | None] = [None]
    live_context: list[tuple[Any, tuple[Any, ...]]] = [(None, ())]

    def make_change(other_overlays: BlockOverlays):
        def apply_publish(values: dict[str, str]) -> None:
            outcome[0] = None
            operation_result[0] = None
            live_context[0] = (None, ())
            if is_group:
                live_entries, live_state = fold_group_values(conversation_id, values, ctx.group_entries, app=app)
                live_block = next(
                    (entry for entry in live_entries if entry.entry_id == block_id and entry.system is None),
                    None,
                )
                if live_block is None:
                    raise DaemonRequestError(
                        ipc_errors.BLOCK_NOT_FOUND, "this conversation has no block with this id",
                        {"conversationId": conversation_id, "blockId": block_id},
                    )
                if live_block.kind != "recap":
                    raise DaemonRequestError(
                        ipc_errors.BLOCK_NOT_PUBLISHABLE, "only recap blocks can be published to the feed",
                        {"conversationId": conversation_id, "blockId": block_id},
                    )
                live_member = live_state.member(str(caller_id))
                if live_member is None:
                    raise not_member(conversation_id)
                is_owner, joined_at_ms = live_member.manager, live_member.joined_at_ms
                is_human = live_member.kind == "user"
                live_author_id = live_block.sender
            else:
                members, live_blocks, _live_overlays = load_direct(app, conversation_id, caller_subject)
                if caller_id is None or caller_id not in members:
                    raise not_member(conversation_id)
                live_block = live_blocks.get(block_id)
                if live_block is None:
                    raise DaemonRequestError(
                        ipc_errors.BLOCK_NOT_FOUND, "this conversation has no block with this id",
                        {"conversationId": conversation_id, "blockId": block_id},
                    )
                if live_block.kind != "recap":
                    raise DaemonRequestError(
                        ipc_errors.BLOCK_NOT_PUBLISHABLE, "only recap blocks can be published to the feed",
                        {"conversationId": conversation_id, "blockId": block_id},
                    )
                live_entries, live_state = (), None
                is_owner, joined_at_ms, is_human = caller_id == owner_member_id(app), 0, parse_user_uri(caller_id) is not None
                live_author_id = live_block.author_id
            live_context[0] = (live_state, live_entries)
            live_overlays = merge_overlays((other_overlays, parse_block_overlays(values)))
            if publication_operation_key is not None:
                previous_operation = live_overlays.publish_operations.get(publication_operation_key)
                if previous_operation is not None:
                    if previous_operation.caller != str(caller_id) or previous_operation.block_id != block_id:
                        raise DaemonRequestError(
                            ipc_errors.INVALID_ARGUMENT,
                            "publish confirmation does not match the original operation",
                            {"reason": "publish-confirmation-conflict", "field": "operationKey"},
                        )
                    if expected_message is not None or expected_tags is not None:
                        message_digest, tags_digest = _content_digest(
                            expected_message if expected_message is not None else "",
                            expected_tags if expected_tags is not None else (),
                        )
                        if (
                            expected_message is not None and message_digest != previous_operation.message_digest
                        ) or (
                            expected_tags is not None and tags_digest != previous_operation.tags_digest
                        ):
                            raise DaemonRequestError(
                                ipc_errors.INVALID_ARGUMENT,
                                "publish confirmation does not match the original operation",
                                {
                                    "reason": "publish-confirmation-conflict",
                                    "field": "message" if expected_message is not None and message_digest != previous_operation.message_digest else "tags",
                                },
                            )
                    if "expectedEditedAtMs" in params and expected_edited_at != previous_operation.edited_at_ms:
                        raise DaemonRequestError(
                            ipc_errors.INVALID_ARGUMENT,
                            "publish confirmation does not match the original operation",
                            {"reason": "publish-confirmation-conflict", "field": "editedAtMs"},
                        )
                    if has_expected_published_version and expected_published_version != previous_operation.expected_published_version_ms:
                        raise DaemonRequestError(
                            ipc_errors.INVALID_ARGUMENT,
                            "publish confirmation does not match the original operation",
                            {"reason": "publish-confirmation-conflict", "field": "publishedVersionMs"},
                        )
                    operation_result[0] = BlockPublish(
                        block_id,
                        previous_operation.published,
                        previous_operation.published_by,
                        previous_operation.published_at_ms,
                        previous_operation.published_version_ms,
                    )
                    outcome[0] = live_overlays.publishes.get(block_id)
                    return
                if confirm_only:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        "publish operation was not recorded",
                        {"reason": "publish-operation-unavailable", "field": "operationKey"},
                    )
            current_publish = live_overlays.publishes.get(block_id)
            current_published_at = current_publish.published_at_ms if current_publish and current_publish.published else None
            if has_expected_published_at and current_published_at != expected_published_at:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "publish confirmation does not match the current published state",
                    {"reason": "publish-confirmation-conflict", "field": "publishedAtMs"},
                )
            if has_expected_published_version and (
                current_publish.updated_at_ms if current_publish is not None else None
            ) != expected_published_version:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "publish confirmation does not match the current publication version",
                    {"reason": "publish-confirmation-conflict", "field": "publishedVersionMs"},
                )
            if published and (
                expected_message is not None
                or expected_tags is not None
                or has_expected_edited_at
                or expected_operation_key is not None
                or publication_operation_key is not None
            ):
                edit = live_overlays.edits.get(block_id)
                if is_group:
                    current_message = edit.message if edit is not None else live_block.body.decode("utf-8", errors="replace")
                    current_tags = edit.tags if edit is not None and edit.tags is not None else live_block.tags
                    current_edited_at = edit.edited_at_ms if edit is not None else None
                    operation_hash = live_block.operation_key_sha256
                else:
                    current_message = edit.message if edit is not None else live_block.base_message
                    current_tags = edit.tags if edit is not None and edit.tags is not None else live_block.base_tags
                    current_edited_at = edit.edited_at_ms if edit is not None else None
                    operation_hash = None
                if expected_message is not None and current_message != expected_message:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        "publish confirmation does not match the current recap text",
                        {"reason": "publish-confirmation-conflict", "field": "message"},
                    )
                if expected_tags is not None and tuple(current_tags) != tuple(expected_tags):
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        "publish confirmation does not match the current recap tags",
                        {"reason": "publish-confirmation-conflict", "field": "tags"},
                    )
                if has_expected_edited_at and current_edited_at != expected_edited_at:
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        "publish confirmation does not match the current recap version",
                        {"reason": "publish-confirmation-conflict", "field": "editedAtMs"},
                    )
                if expected_operation_key is not None and operation_hash != hashlib.sha256(
                    expected_operation_key.encode("utf-8")
                ).hexdigest():
                    raise DaemonRequestError(
                        ipc_errors.INVALID_ARGUMENT,
                        "publish confirmation does not match the original post",
                        {"reason": "publish-confirmation-conflict", "field": "operationKey"},
                    )
            current = live_overlays.publishes.get(block_id)
            currently_published = current is not None and current.published
            now_ms = time.time_ns() // 1_000_000
            updated_at_ms = max(now_ms, (current.updated_at_ms + 1) if current is not None else now_ms)

            if published:
                if not effective_can_publish(
                    str(caller_id), is_owner=is_owner, joined_at_ms=joined_at_ms, overlays=live_overlays
                ):
                    raise not_authorized("caller is not on this conversation's publish whitelist")
                if not is_human and live_author_id != caller_id:
                    raise not_authorized("agents may only publish their own recap blocks")
                if currently_published and current and current.published_by and current.published_at_ms is not None:
                    outcome[0] = current
                    return
                record = BlockPublish(block_id, True, str(caller_id), updated_at_ms, updated_at_ms)
                wire = record.to_wire()
                require_overlay_size(wire)
                values[messaging_interface.publish_key(block_id)] = wire
                if publication_operation_key is not None:
                    message_digest, tags_digest = _content_digest(current_message, current_tags)
                    operation = BlockPublish.confirmation_operation(
                        publication_operation_key,
                        block_id,
                        str(caller_id),
                        message_digest,
                        tags_digest,
                        current_edited_at,
                        expected_published_version,
                        True,
                        record.published_by,
                        record.published_at_ms,
                        record.updated_at_ms,
                    )
                    operation_wire = operation.to_wire()
                    require_overlay_size(operation_wire)
                    values[BlockPublish.operation_overlay_key(publication_operation_key)] = operation_wire
                outcome[0] = record
                return

            if not (
                is_owner or caller_id == live_author_id
                or (currently_published and current is not None and current.published_by == caller_id)
            ):
                raise not_authorized("only the author, publisher or owner may unpublish this block")
            if not currently_published:
                outcome[0] = current
                return
            record = BlockPublish(block_id, False, None, None, updated_at_ms)
            wire = record.to_wire()
            require_overlay_size(wire)
            values[messaging_interface.publish_key(block_id)] = wire
            outcome[0] = record

        return apply_publish

    mutate_overlay(app, conversation_id, make_change)
    pub_record = outcome[0]
    assert pub_record is not None or operation_result[0] is not None
    operation_confirmed = operation_result[0] is not None and confirm_only
    if pub_record is None:
        pub_record = BlockPublish(block_id, False, None, None, operation_result[0].published_version_ms)
    live_state, live_entries = live_context[0]
    if pub_record is not None and pub_record.published and pub_record.published_by and pub_record.published_at_ms is not None:
        party = party_json(app, pub_record.published_by, group_state=live_state, group_entries=live_entries)
        return _publish_result(conversation_id, block_id, True, party, pub_record.published_at_ms, pub_record.updated_at_ms, operation_confirmed)
    return _publish_result(conversation_id, block_id, False, published_version_ms=pub_record.updated_at_ms if pub_record else None, operation_confirmed=operation_confirmed)


__all__ = ["publish_block", "set_member_publish"]
