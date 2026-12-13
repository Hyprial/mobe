"""Conversation block edit and publish whitelist declarations (feed/recap #746).

Decision notes (feed/recap slice 4a commit 2, #746 §2 & §4, 2026-12-13):

- The four recap-specific methods (``conversations.recaps.list``,
  ``conversations.recap.status``, ``conversations.recap.request``,
  ``conversations.recap.tags.add``) are retired: recaps live as typed
  ``kind: "recap"`` blocks inside the conversation document and are written via
  ordinary messaging, read via ``conversations.history`` and edited via
  ``conversations.block.edit``.
- ``conversations.block.edit`` is the generic author-only own-block edit
  method for both ordinary messages and recap blocks (body ``message`` and/or
  recap ``tags``).  Only the original author may edit; even the conversation
  owner cannot edit another member's block (``CALLER_NOT_AUTHORIZED``).
- ``conversations.members.publish.set`` is the owner-managed publish whitelist
  toggle (``canPublish`` on a conversation member).  Target-value write without
  an idempotency key; only the conversation owner may call it.
- Both methods stay ``DeclaredOnly`` (``unsupported`` / ``DECLARED_ONLY``)
  until Slice 3 lands their real handlers.
"""

from __future__ import annotations

from mobe.kernel import ipc_errors

from ...daemon.declared import (
    AT_MS,
    STRING,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    domain_error,
    obj,
    text,
)
from .. import _HTTP, _IDENTITY, CALLER_ERRORS
from ..group_schema import CONVERSATION_ID, TAG, TAGS

OWNER = "daemon.conversations"
AUDIENCE = ("local-operator", "bound-agent")


def _params(*optional: str, **properties: object) -> dict:
    schema = obj(*optional, **properties)
    schema["properties"] = {**_IDENTITY, **schema["properties"]}
    return schema


NOT_FOUND = domain_error(
    ipc_errors.CONVERSATION_NOT_FOUND, "no readable conversation has this id", conversationId=STRING,
)
NOT_MEMBER = domain_error(
    ipc_errors.CONVERSATION_NOT_MEMBER, "the caller is not a current member of this conversation",
    conversationId=STRING,
)
BLOCK_NOT_FOUND = domain_error(
    "BLOCK_NOT_FOUND", "this conversation has no block with this id",
    conversationId=STRING, blockId=STRING,
)
BLOCK_NOT_PUBLISHABLE = domain_error(
    "BLOCK_NOT_PUBLISHABLE", "only recap blocks can be published to the feed",
    conversationId=STRING, blockId=STRING,
)
NOT_AUTHORIZED = domain_error(
    ipc_errors.CALLER_NOT_AUTHORIZED, "the caller is not authorized for this block operation",
)
_COMMON = (*CALLER_ERRORS, NOT_FOUND, NOT_MEMBER, UNAVAILABLE_ERROR)


def _spec(name: str, params: dict, result: dict, errors: tuple = (), *, mutates: bool = True):
    return declared_spec(
        name, OWNER, params, result, (*_COMMON, *errors), mutates=mutates,
        scope="conversation-blocks", audience=AUDIENCE, http=_HTTP,
    )


BLOCK_EDIT_SPEC = _spec(
    "conversations.block.edit",
    _params(
        "message", "tags",
        conversationId=CONVERSATION_ID,
        blockId=STRING,
        message=text(4000),
        tags=TAGS,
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
    (BLOCK_NOT_FOUND, NOT_AUTHORIZED),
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

SPECS = (BLOCK_EDIT_SPEC, MEMBERS_PUBLISH_SET_SPEC)
BINDINGS = declared_bindings(*SPECS)

__all__ = [
    "BINDINGS",
    "BLOCK_EDIT_SPEC",
    "BLOCK_NOT_FOUND",
    "BLOCK_NOT_PUBLISHABLE",
    "CONVERSATION_ID",
    "MEMBERS_PUBLISH_SET_SPEC",
    "NOT_AUTHORIZED",
    "NOT_FOUND",
    "NOT_MEMBER",
    "SPECS",
    "TAG",
    "TAGS",
]
