"""The conversation-backed feed (动态): declared ahead of its implementation (#746).

Decision notes (feed/recap slice 4a commit 2, #746 §4 & §5, 2026-12-13):

- There is no separate feed store and no ``postId`` or ``recapId``.  Every feed
  item is a published ``kind: "recap"`` block in a conversation the caller can
  read, addressed everywhere by ``(conversationId, blockId)``.  Publishing
  never widens read permissions.
- ``feed.blocks.publish`` is a target-value publish/unpublish switch on the block
  (``published: true | false``, no idempotency key; repeated clicks are
  idempotent).  Both whitelisted humans (any member's recap) and whitelisted
  agents (their own recap) may call it, so it uses the conversation caller
  identity binding (``local-owner-user-selector`` on ``from``) and audience
  ``("local-operator", "bound-agent")``.  Authors, publishers and conversation
  owners may unpublish while still members.
- ``FEED_ITEM`` and ``RELATED`` are flat objects: ``feed.blocks.list`` returns
  ``{items, total, nextCursor}``, ``feed.blocks.get`` returns ``{item}``, content is
  named ``message``, and ``editedAtMs`` is surfaced so readers see when a
  recap block was last updated.
- ``ref`` is ``mobe://feed/<conversationId>/<blockId>``, independent of host,
  port or organisation display name, resolved by ``feed.blocks.ref.resolve`` under
  the reader's own conversation permissions.
- ``feed.blocks.read`` takes a unified ``items`` list of ``{conversationId, blockId}``
  references (1..50, covering both recap blocks and reply messages since
  ``blockId == messageId`` and both share conversation read state) and returns
  ``{cleared}``.
- ``feed.blocks.list`` keeps ``tag`` and ``conversationId`` mutually exclusive; the
  daemon enforces that rule with ``INVALID_ARGUMENT`` naming the field.
- ``feed.blocks.publish`` is bound to its live handler in
  ``inbox_surface.blocks`` via ``DaemonApplication`` (Slice 3, 2026-12-13);
  the other nine ``feed.blocks.*`` methods remain ``DeclaredOnly`` until their
  backend handlers land.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodSpec, ipc_errors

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
    INVALID_ERROR,
    LIMIT,
    PARTY,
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

OWNER = "daemon.feed"
AUDIENCE_ALL = ("local-operator", "bound-agent")
ORG = {**STRING, "description": "The organisation name; omitted, every readable conversation."}
REF = {"type": "string", "pattern": r"^mobe://feed/[cg]\.[a-z2-7]{26}/[^\s/]+$"}
BLOCK_REF = obj(conversationId=CONVERSATION_ID, blockId=STRING)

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
    canUnpublish={"type": "boolean"},
    likeCount=COUNT,
    liked={"type": "boolean"},
    saved={"type": "boolean"},
    replyCount=COUNT,
    unread={"type": "boolean"},
)
REPLY_TO = obj(messageId=STRING, authorName=STRING, excerpt={"type": "string", "maxLength": 280})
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
_COMMON = (INVALID_ERROR, UNAVAILABLE_ERROR)


def _spec(name: str, params: dict, result: dict, errors: tuple = (), *, mutates: bool = False):
    return declared_spec(
        name, OWNER, params, result, (*_COMMON, *errors), mutates=mutates, scope="feed",
    )


def _identity_params(*optional: str, **properties: object) -> dict:
    schema = obj(*optional, **properties)
    schema["properties"] = {**_IDENTITY, **schema["properties"]}
    return schema


_LIST_PARAMS = obj(
    "org", "list", "tag", "conversationId", "cursor", "limit",
    org=ORG,
    list={"enum": ["all", "liked", "saved"]},
    tag=TAG,
    conversationId=CONVERSATION_ID,
    cursor=CURSOR,
    limit=LIMIT,
)
_READ_ITEMS = {"type": "array", "items": BLOCK_REF, "minItems": 1, "maxItems": 50}

PUBLISH_SPEC = MethodSpec(
    name="feed.blocks.publish",
    owner=OWNER,
    params_schema=_identity_params(
        conversationId=CONVERSATION_ID,
        blockId=STRING,
        published={"type": "boolean"},
    ),
    result_schema=obj(
        conversationId=CONVERSATION_ID,
        blockId=STRING,
        published={"type": "boolean"},
        publishedBy=nullable(PARTY),
        publishedAtMs=nullable(AT_MS),
    ),
    errors=(
        *CALLER_ERRORS,
        NOT_FOUND,
        NOT_MEMBER,
        BLOCK_NOT_FOUND_ERROR,
        NOT_AUTHORIZED,
        BLOCK_NOT_PUBLISHABLE_ERROR,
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
LIST_SPEC = _spec(
    "feed.blocks.list", _LIST_PARAMS, page("items", FEED_ITEM, total=COUNT), (NOT_FOUND, ORG_NOT_JOINED),
)
GET_SPEC = _spec(
    "feed.blocks.get",
    obj("org", conversationId=CONVERSATION_ID, blockId=STRING, org=ORG),
    obj(item=FEED_ITEM),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR, ORG_NOT_JOINED),
)
LIKE_SET_SPEC = _spec(
    "feed.blocks.like.set",
    obj(conversationId=CONVERSATION_ID, blockId=STRING, liked={"type": "boolean"}),
    obj(conversationId=CONVERSATION_ID, blockId=STRING, liked={"type": "boolean"}, likeCount=COUNT),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
    mutates=True,
)
SAVE_SET_SPEC = _spec(
    "feed.blocks.save.set",
    obj(conversationId=CONVERSATION_ID, blockId=STRING, saved={"type": "boolean"}),
    obj(conversationId=CONVERSATION_ID, blockId=STRING, saved={"type": "boolean"}),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
    mutates=True,
)
READ_SPEC = _spec(
    "feed.blocks.read",
    obj(items=_READ_ITEMS),
    obj(cleared={"type": "array", "items": BLOCK_REF}),
    mutates=True,
)
RELATED_LIST_SPEC = _spec(
    "feed.blocks.related.list",
    obj("org", "cursor", "limit", org=ORG, cursor=CURSOR, limit=LIMIT),
    page("items", RELATED),
    (ORG_NOT_JOINED,),
)
STATUS_SPEC = _spec(
    "feed.blocks.status",
    obj("org", org=ORG),
    obj(relatedUnread=COUNT, hasUnreadPosts={"type": "boolean"}),
    (ORG_NOT_JOINED,),
)
REPLIES_LIST_SPEC = _spec(
    "feed.blocks.replies.list",
    obj("cursor", "limit", conversationId=CONVERSATION_ID, blockId=STRING, cursor=CURSOR, limit=LIMIT),
    page("replies", REPLY),
    (NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
)
REF_RESOLVE_SPEC = _spec(
    "feed.blocks.ref.resolve",
    obj(ref={**STRING, "description": "A reference as FeedItem.ref spells it."}),
    obj(conversationId=CONVERSATION_ID, blockId=STRING, org=nullable(STRING)),
    (REF_INVALID, NOT_FOUND, NOT_MEMBER, BLOCK_NOT_FOUND_ERROR),
)

def feed_blocks_publish(
    app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    return app._ipc_feed_blocks_publish(
        dict(params), _trusted_message_origin=trusted_message_origin
    )


_DECLARED_ONLY_SPECS = (
    LIST_SPEC, GET_SPEC, LIKE_SET_SPEC, SAVE_SET_SPEC, READ_SPEC,
    RELATED_LIST_SPEC, STATUS_SPEC, REPLIES_LIST_SPEC, REF_RESOLVE_SPEC,
)
SPECS = (PUBLISH_SPEC, *_DECLARED_ONLY_SPECS)
BINDINGS = ((PUBLISH_SPEC, feed_blocks_publish), *declared_bindings(*_DECLARED_ONLY_SPECS))

__all__ = ["BINDINGS", "BLOCK_REF", "FEED_ITEM", "REF", "SPECS", "feed_blocks_publish"]
