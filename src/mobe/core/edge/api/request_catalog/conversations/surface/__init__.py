"""Conversation unread state, group title and direct lookup (GUI rework C, declared only).

Decision notes (C-methods §2.2, decisions D02, owner #2, P1 R5/R7/R10, 2026-12-08):

- Read state is one record per person and message.  ``conversations.read.mark``
  and ``feed.read`` with ``messageIds`` write the same record (D02), so a
  comment read in the feed is read in its conversation too.
- ``conversations.unread.list`` leaves ``conversations.list`` unchanged: the
  GUI asks for the counts of the heads it shows.  Ids the caller cannot read
  are left out of the answer, not refused.
- ``conversations.title.set`` renames a group (owner #2); like the member
  changes only the owner may call it and it is keyed.  The group avatar is
  ``avatar.set`` on the group's ``g.`` id.
- ``conversations.find`` answers the direct conversation the GUI opens for a
  target: its default one.  A list head's ``peer`` and a ``targets`` row's
  ``targetUri`` may spell the same agent differently (name form or ``a.<id>``
  form), so the GUI does not compare them itself.
"""

from __future__ import annotations

from mobe.kernel import ipc_errors

from ...daemon.declared import (
    COUNT,
    IDEMPOTENCY_KEY,
    OPERATION_ID,
    REPLAYED,
    STRING,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    domain_error,
    nullable,
    obj,
    text,
)
from .. import _HTTP, _IDENTITY, CALLER_ERRORS
from ..group_schema import GROUP_ID
from ..recap import CONVERSATION_ID, NOT_FOUND, NOT_MEMBER

OWNER = "daemon.conversations"
AUDIENCE = ("local-operator", "bound-agent")


def _params(*optional: str, **properties: object) -> dict:
    schema = obj(*optional, **properties)
    schema["properties"] = {**_IDENTITY, **schema["properties"]}
    return schema


def _spec(name, params, result, errors=(), *, mutates=False, echo_key=False):
    return declared_spec(
        name, OWNER, params, result, (*CALLER_ERRORS, UNAVAILABLE_ERROR, *errors),
        mutates=mutates, scope="conversation-surface", audience=AUDIENCE, http=_HTTP,
        echo_key=echo_key,
    )


PREVIEW = obj(
    messageId=STRING,
    fromDisplayName=STRING,
    excerpt={"type": "string", "maxLength": 280},
    bodyOmitted={"type": "boolean", "description": "True when the record holds no body to excerpt."},
)
UNREAD = obj(
    conversationId=CONVERSATION_ID,
    unreadCount=COUNT,
    lastReadMessageId=nullable(STRING),
    preview=nullable(PREVIEW),
)
NOT_IN_CONVERSATION = domain_error(
    "MESSAGE_NOT_IN_CONVERSATION", "the message does not belong to this conversation",
    conversationId=STRING, messageId=STRING,
)
NOT_AUTHORIZED = domain_error(
    ipc_errors.CALLER_NOT_AUTHORIZED, "only the owner renames a group",
)
UNSUPPORTED_TARGET = domain_error(
    ipc_errors.UNSUPPORTED_TARGET, "the target names neither an agent nor a person",
    target=STRING,
)

UNREAD_LIST_SPEC = _spec(
    "conversations.unread.list",
    _params(
        "conversationIds",
        conversationIds={"type": "array", "items": CONVERSATION_ID, "minItems": 1, "maxItems": 200},
    ),
    obj(items={"type": "array", "items": UNREAD}),
)
READ_MARK_SPEC = _spec(
    "conversations.read.mark",
    _params(conversationId=CONVERSATION_ID, throughMessageId=STRING),
    obj(conversationId=CONVERSATION_ID, unreadCount=COUNT, lastReadMessageId=STRING),
    (NOT_FOUND, NOT_MEMBER, NOT_IN_CONVERSATION),
    mutates=True,
)
TITLE_SET_SPEC = _spec(
    "conversations.title.set",
    _params(conversationId=GROUP_ID, title=text(200), idempotencyKey=IDEMPOTENCY_KEY),
    obj(conversationId=GROUP_ID, title=STRING, operationId=OPERATION_ID, replayed=REPLAYED),
    (NOT_FOUND, NOT_MEMBER, NOT_AUTHORIZED),
    mutates=True,
    echo_key=True,
)
FIND_SPEC = _spec(
    "conversations.find",
    _params(target={**STRING, "description": "An agent's address or a.<id>, or a person's user:<owner>."}),
    obj(conversationId=nullable(CONVERSATION_ID)),
    (UNSUPPORTED_TARGET,),
)

SPECS = (UNREAD_LIST_SPEC, READ_MARK_SPEC, TITLE_SET_SPEC, FIND_SPEC)
BINDINGS = declared_bindings(*SPECS)

__all__ = ["BINDINGS", "SPECS"]
