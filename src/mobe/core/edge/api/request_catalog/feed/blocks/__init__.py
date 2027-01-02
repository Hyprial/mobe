"""The conversation-backed feed (动态): live handlers for the ``feed.blocks.*`` methods (#746).

Decision notes (feed/recap #746 §4 & §5, 2026-12-13):

- There is no separate feed store and no ``postId`` or ``recapId``.  Every feed
  item is a published ``kind: "recap"`` block in a conversation the caller can
  read, addressed everywhere by ``(conversationId, blockId)``.  Publishing
  never widens read permissions.
- The original ten ``feed.blocks.*`` methods share the conversation caller rule and HTTP
  identity binding (``local-owner-user-selector`` on ``from``, ``_IDENTITY``
  aliases forbidden over HTTP, ``audience=("local-operator", "bound-agent")``)
  so ``app._history_caller`` authorizes both HTTP and IPC callers uniformly.
- ``feed.blocks.publish`` is bound to ``inbox_surface.blocks`` (Slice 3); the
  remaining nine query and interaction methods (``list``, ``get``, ``like.set``,
  ``save.set``, ``read``, ``related.list``, ``status``, ``replies.list``,
  ``ref.resolve``) are bound to ``mobe.core.app.application.messaging.feed``
  via ``FeedPort.dispatch_feed_request``. The old post-based methods have been removed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ....ports import FeedPort
from ...conversations import _HTTP, _IDENTITY, CALLER_ERRORS
from ...conversations.blocks import (
    BLOCK_NOT_FOUND_ERROR,
    BLOCK_NOT_PUBLISHABLE_ERROR,
    CONVERSATION_ID,
    NOT_AUTHORIZED,
    NOT_FOUND,
    NOT_MEMBER,
    TAG,
    TAGS,
)
from ...daemon.declared import (
    AT_MS,
    COUNT,
    CURSOR,
    LIMIT,
    PARTY,
    STRING,
    UNAVAILABLE_ERROR,
    domain_error,
    outcome_unknown_error,
    nullable,
    obj,
    page,
    text,
)

FEED_OUTCOME_UNKNOWN_ERROR = outcome_unknown_error(
    "the feed write may or may not be saved; read the block state before writing again"
)

OWNER = "daemon.feed"
AUDIENCE_ALL = ("local-operator", "bound-agent")
ORG = {**STRING, "description": "The organisation name; omitted, every readable conversation."}
REF = {"type": "string", "pattern": r"^mobe://feed/[cg]\.[a-z2-7]{26}/[^\s/]+$"}
BLOCK_REF = obj(conversationId=CONVERSATION_ID, blockId=STRING)
REPLY_TO = obj(messageId=STRING, authorName=STRING, excerpt={"type": "string", "maxLength": 280})

FEED_ITEM = obj(
    conversationId=CONVERSATION_ID,
    blockId=STRING,
    ref=REF,
    conversationKind={"enum": ["group", "direct"]},
    conversationTitle=nullable(STRING),
    org=nullable(STRING),
    canReply={"type": "boolean"},
    author=PARTY,
    message=text(4000),
    tags=TAGS,
    createdAtMs=AT_MS,
    editedAtMs=nullable(AT_MS),
    publishedBy=PARTY,
    publishedAtMs=AT_MS,
    publishedVersionMs=AT_MS,
    canUnpublish={"type": "boolean"},
    likeCount=COUNT,
    liked={"type": "boolean"},
    saved={"type": "boolean"},
    replyCount=COUNT,
    unread={"type": "boolean"},
    sourceMessage=nullable(REPLY_TO),
)
REPLY = obj(
    messageId=STRING, **{"from": PARTY}, message={"type": "string"}, createdAtMs=AT_MS,
    replyTo=nullable(REPLY_TO),
)
RELATED = obj(
    eventId=STRING,
    kind={"enum": ["reply", "mention"]},
    **{"from": PARTY},
    conversationId=CONVERSATION_ID,
    blockId=STRING,
    blockExcerpt={"type": "string", "maxLength": 280},
    messageId=STRING,
    excerpt={"type": "string", "maxLength": 280},
    atMs=AT_MS,
    unread={"type": "boolean"},
)

REF_INVALID = domain_error(ipc_errors.FEED_REF_INVALID, "the reference is not a mobe feed reference", ref=STRING)
ORG_NOT_JOINED = domain_error(
    ipc_errors.ORG_SPACE_NOT_JOINED, "this device has not joined the organisation's space", org=STRING,
)
_FEED_INVALID_ERROR = MethodError(
    ipc_errors.INVALID_ARGUMENT,
    obj(
        "sender", "field", "reason", "unexpectedFields",
        sender=STRING,
        field=STRING,
        reason=STRING,
        unexpectedFields={"type": "array", "items": STRING},
    ),
    description="params, cursor or caller selector rejected",
)
_FEED_CALLER_ERRORS = (
    _FEED_INVALID_ERROR,
    *(err for err in CALLER_ERRORS if err.code != ipc_errors.INVALID_ARGUMENT),
)
_COMMON = (*_FEED_CALLER_ERRORS, UNAVAILABLE_ERROR)


def _identity_params(*optional: str, **properties: object) -> dict:
    schema = obj(*optional, **properties)
    schema["properties"] = {**_IDENTITY, **schema["properties"]}
    return schema


def _live_spec(
    name: str,
    params: dict,
    result: dict,
    errors: tuple[MethodError, ...] = (),
    *,
    mutates: bool = False,
    audience: tuple[str, ...] = AUDIENCE_ALL,
) -> MethodSpec:
    return MethodSpec(
        name=name,
        owner=OWNER,
        params_schema=params,
        result_schema=result,
        errors=(*_COMMON, *errors, *((FEED_OUTCOME_UNKNOWN_ERROR,) if mutates else ())),
        mode="unary",
        mutates=mutates,
        retry="never" if mutates else "safe",
        audience=audience,
        http_exposed=True,
        http_binding=_HTTP,
        confirmation="none",
        idempotency=IdempotencySpec(mode="never" if mutates else "safe", scope="feed"),
    )


_LIST_PARAMS = _identity_params(
    "org", "list", "tag", "conversationId", "cursor", "limit",
    org=ORG,
    list={"enum": ["all", "liked", "saved"]},
    tag=TAG,
    conversationId=CONVERSATION_ID,
    cursor=CURSOR,
    limit=LIMIT,
)
_READ_ITEMS = {"type": "array", "items": BLOCK_REF, "minItems": 1, "maxItems": 50}

_PUBLISH_PARAMS = _identity_params(
    conversationId=CONVERSATION_ID,
    blockId=STRING,
    published={"type": "boolean"},
)
_PUBLISH_PARAMS["properties"].update({
    "expectedMessage": {**STRING, "maxLength": 4000},
    "expectedTags": {"type": "array", "maxItems": 8, "items": {**STRING, "maxLength": 32}},
    "expectedEditedAtMs": {"oneOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]},
    "expectedPublishedAtMs": {"oneOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]},
    "expectedPublishedVersionMs": {"oneOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]},
    "expectedOperationKey": {**STRING, "minLength": 22, "maxLength": 128},
    "publicationOperationKey": {**STRING, "minLength": 16, "maxLength": 128},
    "confirmOnly": {"type": "boolean"},
})

PUBLISH_SPEC = MethodSpec(
    name="feed.blocks.publish",
    owner=OWNER,
    params_schema=_PUBLISH_PARAMS,
    result_schema=obj(
        conversationId=CONVERSATION_ID,
        blockId=STRING,
        published={"type": "boolean"},
        publishedBy=nullable(PARTY),
        publishedAtMs=nullable(AT_MS),
        publishedVersionMs=nullable(AT_MS),
        operationConfirmed={"type": "boolean"},
    ),
    errors=(
        *_FEED_CALLER_ERRORS,
        NOT_FOUND,
        NOT_MEMBER,
        BLOCK_NOT_FOUND_ERROR,
        NOT_AUTHORIZED,
        BLOCK_NOT_PUBLISHABLE_ERROR,
        FEED_OUTCOME_UNKNOWN_ERROR,
        UNAVAILABLE_ERROR,
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=AUDIENCE_ALL,
    http_exposed=True,
    http_binding=_HTTP,
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="feed"),
)
LIST_SPEC = _live_spec(
    "feed.blocks.list",
    _LIST_PARAMS,
    page("items", FEED_ITEM, total=COUNT),
    (NOT_FOUND, NOT_MEMBER, ORG_NOT_JOINED),
)
RECOVER_SPEC = _live_spec(
    "feed.blocks.recover",
    _identity_params(
        "org", "tag", "conversationId", "blockId", "cursor", "ticket", "limit",
        org=ORG, tag=TAG, conversationId=CONVERSATION_ID, blockId=STRING, cursor=CURSOR,
        ticket=STRING, limit=LIMIT,
    ),
    page(
        "items",
        obj("likeCount", "liked", "saved", "replyCount", "unread",
            **FEED_ITEM["properties"], remoteOnly={"type": "boolean"}),
        total=nullable(COUNT),
        ticket=STRING,
        state={"enum": ["syncing", "complete", "partial", "unpaired"]},
    ),
    (NOT_FOUND, NOT_MEMBER, ORG_NOT_JOINED, NOT_AUTHORIZED),
    audience=("local-operator",),
)
GET_SPEC = _live_spec(
    "feed.blocks.get",
    _identity_params("org", conversationId=CONVERSATION_ID, blockId=STRING, org=ORG),
    obj(item=FEED_ITEM),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR, ORG_NOT_JOINED),
)
LIKE_SET_SPEC = _live_spec(
    "feed.blocks.like.set",
    _identity_params(conversationId=CONVERSATION_ID, blockId=STRING, liked={"type": "boolean"}),
    obj(conversationId=CONVERSATION_ID, blockId=STRING, liked={"type": "boolean"}, likeCount=COUNT),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
    mutates=True,
)
SAVE_SET_SPEC = _live_spec(
    "feed.blocks.save.set",
    _identity_params(conversationId=CONVERSATION_ID, blockId=STRING, saved={"type": "boolean"}),
    obj(conversationId=CONVERSATION_ID, blockId=STRING, saved={"type": "boolean"}),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
    mutates=True,
)
READ_SPEC = _live_spec(
    "feed.blocks.read",
    _identity_params(items=_READ_ITEMS),
    obj(cleared={"type": "array", "items": BLOCK_REF}),
    mutates=True,
)
RELATED_LIST_SPEC = _live_spec(
    "feed.blocks.related.list",
    _identity_params("org", "cursor", "limit", org=ORG, cursor=CURSOR, limit=LIMIT),
    page("items", RELATED),
    (ORG_NOT_JOINED,),
)
STATUS_SPEC = _live_spec(
    "feed.blocks.status",
    _identity_params("org", org=ORG),
    obj(relatedUnread=COUNT, hasUnreadPosts={"type": "boolean"}),
    (ORG_NOT_JOINED,),
)
REPLIES_LIST_SPEC = _live_spec(
    "feed.blocks.replies.list",
    _identity_params("cursor", "limit", conversationId=CONVERSATION_ID, blockId=STRING, cursor=CURSOR, limit=LIMIT),
    page("replies", REPLY),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
)
REF_RESOLVE_SPEC = _live_spec(
    "feed.blocks.ref.resolve",
    _identity_params(ref={**STRING, "description": "A reference as FeedItem.ref spells it."}),
    obj(conversationId=CONVERSATION_ID, blockId=STRING, org=nullable(STRING)),
    (REF_INVALID, NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
)


def feed_blocks_publish(
    app: FeedPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    return app.publish_feed_block(
        dict(params), _trusted_message_origin=trusted_message_origin
    )


def _feed_handler(method: str):
    def handle(
        app: FeedPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> dict[str, Any]:
        return app.dispatch_feed_request(
            method, dict(params), _trusted_message_origin=trusted_message_origin,
        )

    handle.__name__ = method.replace(".", "_")
    return handle


_QUERY_SPECS = (
    LIST_SPEC, RECOVER_SPEC, GET_SPEC, LIKE_SET_SPEC, SAVE_SET_SPEC, READ_SPEC,
    RELATED_LIST_SPEC, STATUS_SPEC, REPLIES_LIST_SPEC, REF_RESOLVE_SPEC,
)
SPECS = (PUBLISH_SPEC, *_QUERY_SPECS)
BINDINGS = (
    (PUBLISH_SPEC, feed_blocks_publish),
    *((spec, _feed_handler(spec.name)) for spec in _QUERY_SPECS),
)

__all__ = ["BINDINGS", "BLOCK_REF", "FEED_ITEM", "REF", "SPECS", "feed_blocks_publish"]
