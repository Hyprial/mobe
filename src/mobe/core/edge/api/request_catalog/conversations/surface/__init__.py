"""Group read positions. Group title and direct lookup remain declared only.

Decision notes (C-methods §2.2, decisions D02, owner #2, P1 R5/R7/R10, 2026-12-08):

- Read state is a watermark per viewer and conversation.  ``conversations.read.mark``
  and ``feed.blocks.read`` write the same record (D02), so a comment or recap read in
  the feed is read in its conversation too.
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

from collections.abc import Mapping
from functools import partial
from typing import Any

from mobe.kernel import ipc_errors, is_group_id_segment

from ....ports import ConversationsPort
from ...daemon.declared import (
    COUNT,
    DeclaredOnly,
    IDEMPOTENCY_KEY,
    OPERATION_ID,
    OUTCOME_UNKNOWN_ERROR,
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
from ..blocks import CONVERSATION_ID, NOT_FOUND, NOT_MEMBER
from ..group_schema import GROUP_ID

OWNER = "daemon.conversations"
AUDIENCE = ("local-operator", "bound-agent")


def _params(*optional: str, **properties: object) -> dict:
    schema = obj(*optional, **properties)
    schema["properties"] = {**_IDENTITY, **schema["properties"]}
    return schema


def _spec(name, params, result, errors=(), *, mutates=False, echo_key=False):
    return declared_spec(
        name, OWNER, params, result,
        (*CALLER_ERRORS, UNAVAILABLE_ERROR, *((OUTCOME_UNKNOWN_ERROR,) if mutates else ()), *errors),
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
    ipc_errors.MESSAGE_NOT_IN_CONVERSATION, "the message does not belong to this conversation",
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
        conversationIds={"description": "Group conversations only. Omit for all groups. Direct ids are unsupported.",
                         "type": "array", "items": CONVERSATION_ID, "minItems": 1, "maxItems": 200},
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


def _group_read(
    method: str,
    app: ConversationsPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    ids = [params["conversationId"]] if "conversationId" in params else params.get("conversationIds", ())
    if any(not is_group_id_segment(cid) for cid in ids):
        return DeclaredOnly(method)(app, params, trusted_message_origin=trusted_message_origin)
    return app.dispatch_group_request(method, dict(params), _trusted_message_origin=trusted_message_origin)


BINDINGS = (
    (UNREAD_LIST_SPEC, partial(_group_read, UNREAD_LIST_SPEC.name)),
    (READ_MARK_SPEC, partial(_group_read, READ_MARK_SPEC.name)),
    *declared_bindings(TITLE_SET_SPEC, FIND_SPEC),
)

__all__ = ["BINDINGS", "SPECS"]
