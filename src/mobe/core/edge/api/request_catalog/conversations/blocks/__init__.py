"""Conversation block edit and publish whitelist declarations (feed/recap #746).

Decision notes (feed/recap slice 4a commit 2, #746 §2 & §4, 2026-12-13):

- Recaps use the ordinary message write path. Their ``kind`` is ``recap``
  in ``conversations.history``. The block operations below use the original
  conversation and block identifiers.
- ``conversations.block.edit`` is the generic author-only own-block edit
  method for both ordinary messages and recap blocks (body ``message`` and/or
  recap ``tags``).  Only the original author may edit; even the conversation
  owner cannot edit another member's block (``CALLER_NOT_AUTHORIZED``).
- ``conversations.members.publish.set`` is the owner-managed publish whitelist
  toggle (``canPublish`` on a conversation member).  Target-value write without
  an idempotency key; only the conversation owner may call it.
- Both methods are bound to live handlers in ``inbox_surface.blocks`` via
  ``DaemonApplication`` (Slice 3, 2026-12-13); they are no longer
  ``DeclaredOnly``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ....ports import ConversationsPort
from ...daemon.declared import (
    AT_MS,
    OUTCOME_UNKNOWN_ERROR,
    STRING,
    UNAVAILABLE_ERROR,
    domain_error,
    obj,
    nullable,
    text,
)
from .. import _HTTP, _IDENTITY, CALLER_ERRORS, REMOVED_REASON
from ..group_schema import CONVERSATION_ID, TAG, TAGS

OWNER = "daemon.conversations"
AUDIENCE = ("local-operator", "bound-agent")
JsonObject = dict[str, Any]


def _params(*optional: str, **properties: object) -> dict:
    schema = obj(*optional, **properties)
    schema["properties"] = {**_IDENTITY, **schema["properties"]}
    return schema


NOT_FOUND = domain_error(
    ipc_errors.CONVERSATION_NOT_FOUND, "no readable conversation has this id", conversationId=STRING,
)
NOT_MEMBER = MethodError(
    ipc_errors.CONVERSATION_NOT_MEMBER, obj("reason", conversationId=STRING, reason=REMOVED_REASON),
    description="the caller is not a current member of this conversation",
)
BLOCK_NOT_FOUND_ERROR = domain_error(
    ipc_errors.BLOCK_NOT_FOUND, "this conversation has no block with this id",
    conversationId=STRING, blockId=STRING,
)
BLOCK_NOT_PUBLISHABLE_ERROR = domain_error(
    ipc_errors.BLOCK_NOT_PUBLISHABLE, "only recap blocks can be published to the feed",
    conversationId=STRING, blockId=STRING,
)
NOT_AUTHORIZED = domain_error(
    ipc_errors.CALLER_NOT_AUTHORIZED, "the caller is not authorized for this block operation",
)
_COMMON = (*CALLER_ERRORS, NOT_FOUND, NOT_MEMBER, UNAVAILABLE_ERROR)


def _spec(name: str, params: dict, result: dict, errors: tuple = (), *, mutates: bool = True):
    return MethodSpec(
        name=name,
        owner=OWNER,
        params_schema=params,
        result_schema=result,
        errors=(*_COMMON, *((OUTCOME_UNKNOWN_ERROR,) if mutates else ()), *errors),
        mode="unary",
        mutates=mutates,
        retry="never" if mutates else "safe",
        audience=AUDIENCE,
        http_exposed=True,
        http_binding=_HTTP,
        confirmation="none",
        idempotency=IdempotencySpec(mode="never" if mutates else "safe", scope="conversation-blocks"),
    )


BLOCK_EDIT_SPEC = _spec(
    "conversations.block.edit",
    _params(
        "message", "tags", "expectedEditedAtMs",
        conversationId=CONVERSATION_ID,
        blockId=STRING,
        message=text(4000),
        tags=TAGS,
        expectedEditedAtMs=nullable(AT_MS),
    ),
    obj(
        "tags",
        conversationId=CONVERSATION_ID,
        blockId=STRING,
        kind={"enum": ["message", "recap"]},
        message={"type": "string"},
        tags=TAGS,
        editedAtMs=AT_MS,
    ),
    (BLOCK_NOT_FOUND_ERROR, NOT_AUTHORIZED),
)
MEMBERS_PUBLISH_SET_SPEC = _spec(
    "conversations.members.publish.set",
    _params(
        conversationId=CONVERSATION_ID,
        memberId=STRING,
        canPublish={"type": "boolean"},
    ),
    obj(conversationId=CONVERSATION_ID, memberId=STRING, canPublish={"type": "boolean"}),
    (NOT_AUTHORIZED,),
)


def conversations_block_edit(
    app: ConversationsPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> JsonObject:
    return app.edit_conversation_block(
        dict(params), _trusted_message_origin=trusted_message_origin
    )


def conversations_members_publish_set(
    app: ConversationsPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> JsonObject:
    return app.set_conversation_member_publish(
        dict(params), _trusted_message_origin=trusted_message_origin
    )


SPECS = (BLOCK_EDIT_SPEC, MEMBERS_PUBLISH_SET_SPEC)
BINDINGS = (
    (BLOCK_EDIT_SPEC, conversations_block_edit),
    (MEMBERS_PUBLISH_SET_SPEC, conversations_members_publish_set),
)

__all__ = [
    "BINDINGS",
    "BLOCK_EDIT_SPEC",
    "BLOCK_NOT_FOUND_ERROR",
    "BLOCK_NOT_PUBLISHABLE_ERROR",
    "CONVERSATION_ID",
    "MEMBERS_PUBLISH_SET_SPEC",
    "NOT_AUTHORIZED",
    "NOT_FOUND",
    "NOT_MEMBER",
    "SPECS",
    "TAG",
    "TAGS",
    "conversations_block_edit",
    "conversations_members_publish_set",
]
