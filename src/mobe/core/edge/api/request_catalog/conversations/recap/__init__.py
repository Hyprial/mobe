"""Conversation recaps: declared ahead of their implementation (GUI rework C).

Decision notes (C-methods §2.1, decisions D1/D3/D04/D11, owner #6, 2026-12-08):

- A recap is a conversation's summary of its new messages, written by an
  agent of the conversation at a member's request and posted into it as one
  message (the card).  It belongs to the conversation (D1).  It is not the
  per-turn recap an agent home records (``biz_hooks/recap``).
- ``conversations.recaps.list`` answers the structured recaps; the card
  stays an ordinary message of ``conversations.history`` and the GUI joins
  the two on ``anchorMessageId``, so the history schema does not change.
- Only the newest recap can be shared: an older one is ``superseded`` and
  names its successor.  Tags can be added until the recap is shared (D3);
  the daemon normalises them (no ``#``, no blanks, no duplicates, at most 32
  characters each).
- Whether a member may ask for a recap now is the daemon's rule
  (``conversations.recap.status``), first at two new valid messages
  (owner #6); ``reason`` is a stable code the GUI words.
- A request is keyed: a retry with the same ``idempotencyKey`` replays the
  first answer.  A request while one runs joins it (``state: running``).
- The four methods share the conversation family's caller rule and HTTP
  binding: over HTTP the caller is the owner.
"""

from __future__ import annotations

from mobe.kernel import ipc_errors

from ...daemon.declared import (
    AT_MS,
    COUNT,
    CURSOR,
    IDEMPOTENCY_KEY,
    LIMIT,
    OPERATION_ID,
    PARTY,
    REPLAYED,
    REVISION,
    STRING,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    domain_error,
    nullable,
    obj,
    page,
    text,
)
from .. import _HTTP, _IDENTITY, CALLER_ERRORS
from ..group_schema import DOCUMENT_ID_PATTERN

OWNER = "daemon.conversations"
AUDIENCE = ("local-operator", "bound-agent")
CONVERSATION_ID = {"type": "string", "pattern": DOCUMENT_ID_PATTERN}
RECAP_ID = {"type": "string", "pattern": r"^r\.[a-z2-7]{26}$"}
POST_ID = {"type": "string", "pattern": r"^p\.[a-z2-7]{26}$"}
TAG = {"type": "string", "minLength": 1, "maxLength": 32, "pattern": r"^[^#\s]+$"}
NOT_READY_REASONS = ["too-few-new-messages", "running", "no-agent-member"]

RECAP = obj(
    recapId=RECAP_ID,
    conversationId=CONVERSATION_ID,
    anchorMessageId={**STRING, "description": "The card's message in conversations.history."},
    author=PARTY,
    summary=text(4000),
    tags={"type": "array", "items": TAG, "maxItems": 8},
    throughMessageId={**STRING, "description": "The newest message this recap covers."},
    state={"enum": ["draft", "shared", "superseded"]},
    supersededBy=nullable(RECAP_ID),
    publishedPostId=nullable(POST_ID),
    publishedBy=nullable(obj(id=STRING, displayName=STRING, self={"type": "boolean"})),
    revision=REVISION,
    createdAtMs=AT_MS,
)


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
RECAP_NOT_FOUND = domain_error(
    "RECAP_NOT_FOUND", "this conversation has no recap with this id", recapId=STRING,
)
RECAP_SUPERSEDED = domain_error(
    "RECAP_SUPERSEDED", "a newer recap replaced this one; only the newest can be shared or tagged",
    recapId=STRING, supersededBy=STRING,
)
RECAP_ALREADY_SHARED = domain_error(
    "RECAP_ALREADY_SHARED", "the recap is shared; its tags are fixed", recapId=STRING,
    publishedPostId=STRING,
)
RECAP_REVISION_CONFLICT = domain_error(
    "RECAP_REVISION_CONFLICT", "the recap changed since expectedRevision; the current one is in data",
    recap=RECAP,
)
RECAP_NOT_READY = domain_error(
    "RECAP_NOT_READY", "the conversation cannot be summarised now", reason={"enum": NOT_READY_REASONS},
)
_COMMON = (*CALLER_ERRORS, NOT_FOUND, NOT_MEMBER, UNAVAILABLE_ERROR)


def _spec(name, params, result, errors=(), *, mutates=False, echo_key=False):
    return declared_spec(
        name, OWNER, params, result, (*_COMMON, *errors), mutates=mutates,
        scope="conversation-recap", audience=AUDIENCE, http=_HTTP, echo_key=echo_key,
    )


RECAPS_LIST_SPEC = _spec(
    "conversations.recaps.list",
    _params("cursor", "limit", conversationId=CONVERSATION_ID, cursor=CURSOR, limit=LIMIT),
    page("recaps", RECAP),
)
RECAP_STATUS_SPEC = _spec(
    "conversations.recap.status",
    _params(conversationId=CONVERSATION_ID),
    obj(
        canSummarize={"type": "boolean"},
        reason={"enum": [*NOT_READY_REASONS, None]},
        newMessageCount=COUNT,
        running=nullable(obj(operationId=OPERATION_ID, agent=PARTY)),
    ),
)
RECAP_REQUEST_SPEC = _spec(
    "conversations.recap.request",
    _params(conversationId=CONVERSATION_ID, idempotencyKey=IDEMPOTENCY_KEY),
    obj(operationId=OPERATION_ID, state={"enum": ["accepted", "running"]}, replayed=REPLAYED),
    (RECAP_NOT_READY,),
    mutates=True,
    echo_key=True,
)
RECAP_TAGS_ADD_SPEC = _spec(
    "conversations.recap.tags.add",
    _params(
        conversationId=CONVERSATION_ID,
        recapId=RECAP_ID,
        tags={"type": "array", "items": text(64), "minItems": 1, "maxItems": 8},
        expectedRevision=REVISION,
    ),
    obj(recap=RECAP),
    (RECAP_NOT_FOUND, RECAP_SUPERSEDED, RECAP_ALREADY_SHARED, RECAP_REVISION_CONFLICT),
    mutates=True,
)

SPECS = (RECAPS_LIST_SPEC, RECAP_STATUS_SPEC, RECAP_REQUEST_SPEC, RECAP_TAGS_ADD_SPEC)
BINDINGS = declared_bindings(*SPECS)

__all__ = [
    "BINDINGS",
    "CONVERSATION_ID",
    "NOT_FOUND",
    "NOT_MEMBER",
    "POST_ID",
    "RECAP",
    "RECAP_ID",
    "RECAP_NOT_FOUND",
    "RECAP_SUPERSEDED",
    "SPECS",
    "TAG",
]
