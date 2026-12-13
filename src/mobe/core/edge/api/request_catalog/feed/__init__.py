"""The organisation feed (动态): declared ahead of its implementation (GUI rework C).

Decision notes (C-methods §2.3, decisions D1/D2/D3/D01/D02/D03/D13, owner
#33/#40, confirmed by the GUI rework line 2026-12-08):

- A post is a recap a person shared to an organisation.  The publisher is a
  person (D1): ``feed.publish`` is for the local operator only, and posting
  on an agent's behalf is an open owner question (D12).
- A post lives in the organisation's OrgFS space (``org.list`` ``spaceId``)
  at ``feed/posts/<postId>.json``; a like is one file per writer under
  ``feed/likes/<postId>/``.  Saves and read state are personal and stay in
  the owner-home space.  Who can read a post is who can read that space.
- ``ref`` is ``mobe://<spaceId>/feed/<postId>``: the post's OrgFS read path,
  independent of any GUI port or host, resolved by the reader's own daemon
  under OrgFS permissions (owner #40 as revised).  The segment is the space
  id, not the organisation name: the name is display data and may change.
  ``feed.ref.resolve`` answers ``org`` and ``spaceId`` and the GUI compares
  them with the organisation it shows.
- ``org`` is the organisation name the other org methods take; omitted it
  is the daemon's current organisation.
- Tags are the recap's, fixed when it is shared (D3).  The daemon derives
  ``parent`` (D13): the post shared earlier from the same conversation.
- Sharing a recap that is already shared answers the existing post with
  ``alreadyPublished: true``; it is not an error.  A request with the same
  ``idempotencyKey`` replays the first answer.
- Comments are the conversation's messages: a comment answers the recap's
  card (``replyTo`` the card) or a message that does, so
  ``conversations.post`` does not change.  ``feed.replies.list`` answers that
  reply chain, each message with its id in the conversation (D03).
  Reading it needs membership of that conversation: a reader who sees the
  post but is not a member is refused with ``CONVERSATION_NOT_MEMBER``.
- 与我有关 counts replies to and mentions of the caller, one per event and
  receiver; likes and the caller's own actions are not counted (D01).
  ``feed.read`` with ``messageIds`` writes the conversation read record (D02).
- Two rules stay out of the params schemas because the HTTP projection and
  the generated client take plain object schemas: ``feed.list`` takes
  ``tag`` or ``conversationId``, not both, and ``feed.read`` takes at least
  one id and at most 50 in all.  The daemon refuses a call that breaks them
  with ``INVALID_ARGUMENT`` naming the field.
"""

from __future__ import annotations

from mobe.kernel import ipc_errors

from ..conversations.recap import (
    CONVERSATION_ID,
    NOT_FOUND,
    NOT_MEMBER,
    POST_ID,
    RECAP_ID,
    RECAP_NOT_FOUND,
    RECAP_SUPERSEDED,
    TAG,
)
from ..daemon.declared import (
    AT_MS,
    COUNT,
    CURSOR,
    IDEMPOTENCY_KEY,
    INVALID_ERROR,
    LIMIT,
    OPERATION_ID,
    PARTY,
    REPLAYED,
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
ORG = {**STRING, "description": "The organisation name; omitted, the daemon's current organisation."}
REF = {"type": "string", "pattern": r"^mobe://[^/\s]+/feed/p\.[a-z2-7]{26}$"}
SOURCE = obj(
    conversationId=CONVERSATION_ID,
    kind={"enum": ["group", "direct"]},
    title=nullable(STRING),
    recapId=RECAP_ID,
    recapMessageId={**STRING, "description": "The recap card's message id in the conversation."},
    openable={"type": "boolean", "description": "The caller can open the conversation."},
    canReply={"type": "boolean", "description": "The caller can comment in the conversation."},
)
POST = obj(
    postId=POST_ID,
    org=STRING,
    spaceId=STRING,
    ref=REF,
    publisher=PARTY,
    source=SOURCE,
    summary=text(4000),
    tags={"type": "array", "items": TAG, "maxItems": 8},
    createdAtMs=AT_MS,
    parent=nullable(obj(postId=POST_ID, summary=STRING)),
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
    messageId=STRING,
    excerpt={"type": "string", "maxLength": 280},
    atMs=AT_MS,
    unread={"type": "boolean"},
    post=obj(postId=POST_ID, summary=STRING),
)

POST_NOT_FOUND = domain_error("FEED_POST_NOT_FOUND", "no readable post has this id", postId=STRING)
POST_FORBIDDEN = domain_error(
    "FEED_POST_FORBIDDEN", "the caller cannot read the space that holds this post", postId=STRING,
)
REF_INVALID = domain_error(ipc_errors.FEED_REF_INVALID, "the reference is not a mobe feed reference", ref=STRING)
ORG_NOT_JOINED = domain_error(
    ipc_errors.ORG_SPACE_NOT_JOINED, "this device has not joined the organisation's space", org=STRING,
)
_COMMON = (INVALID_ERROR, UNAVAILABLE_ERROR)


def _spec(name, params, result, errors=(), *, mutates=False, echo_key=False):
    return declared_spec(
        name, OWNER, params, result, (*_COMMON, *errors), mutates=mutates, scope="feed",
        echo_key=echo_key,
    )


_LIST_PARAMS = obj(
    "org", "list", "tag", "conversationId", "cursor", "limit",
    org=ORG,
    list={"enum": ["all", "liked", "saved"]},
    tag=TAG,
    conversationId=CONVERSATION_ID,
    cursor=CURSOR,
    limit=LIMIT,
)
_READ_IDS = {"type": "array", "items": STRING, "minItems": 1, "maxItems": 50}
_READ_PARAMS = obj("postIds", "messageIds", postIds=_READ_IDS, messageIds=_READ_IDS)

PUBLISH_SPEC = _spec(
    "feed.publish",
    obj("org", conversationId=CONVERSATION_ID, recapId=RECAP_ID, org=ORG, idempotencyKey=IDEMPOTENCY_KEY),
    obj(
        post=POST,
        alreadyPublished={"type": "boolean", "description": "The recap was shared before; post is that post."},
        operationId=OPERATION_ID,
        replayed=REPLAYED,
    ),
    (NOT_FOUND, NOT_MEMBER, RECAP_NOT_FOUND, RECAP_SUPERSEDED, ORG_NOT_JOINED),
    mutates=True,
    echo_key=True,
)
LIST_SPEC = _spec(
    "feed.list", _LIST_PARAMS, page("posts", POST, total=COUNT), (NOT_FOUND, ORG_NOT_JOINED),
)
GET_SPEC = _spec(
    "feed.get", obj("org", postId=POST_ID, org=ORG), obj(post=POST),
    (POST_NOT_FOUND, POST_FORBIDDEN, ORG_NOT_JOINED),
)
LIKE_SET_SPEC = _spec(
    "feed.like.set",
    obj(postId=POST_ID, liked={"type": "boolean"}),
    obj(postId=POST_ID, liked={"type": "boolean"}, likeCount=COUNT),
    (POST_NOT_FOUND, POST_FORBIDDEN),
    mutates=True,
)
SAVE_SET_SPEC = _spec(
    "feed.save.set",
    obj(postId=POST_ID, saved={"type": "boolean"}),
    obj(postId=POST_ID, saved={"type": "boolean"}),
    (POST_NOT_FOUND, POST_FORBIDDEN),
    mutates=True,
)
READ_SPEC = _spec(
    "feed.read",
    _READ_PARAMS,
    obj(clearedPostIds={"type": "array", "items": STRING}, clearedMessageIds={"type": "array", "items": STRING}),
    mutates=True,
)
RELATED_LIST_SPEC = _spec(
    "feed.related.list",
    obj("org", "cursor", "limit", org=ORG, cursor=CURSOR, limit=LIMIT),
    page("items", RELATED),
    (ORG_NOT_JOINED,),
)
STATUS_SPEC = _spec(
    "feed.status",
    obj("org", org=ORG),
    obj(relatedUnread=COUNT, hasUnreadPosts={"type": "boolean"}),
    (ORG_NOT_JOINED,),
)
REPLIES_LIST_SPEC = _spec(
    "feed.replies.list",
    obj("cursor", "limit", postId=POST_ID, cursor=CURSOR, limit=LIMIT),
    page("replies", REPLY),
    (POST_NOT_FOUND, POST_FORBIDDEN, NOT_MEMBER),
)
REF_RESOLVE_SPEC = _spec(
    "feed.ref.resolve",
    obj(ref={**STRING, "description": "A reference as FeedPost.ref spells it."}),
    obj(postId=POST_ID, org=STRING, spaceId=STRING),
    (REF_INVALID, POST_NOT_FOUND, POST_FORBIDDEN),
)

SPECS = (
    PUBLISH_SPEC, LIST_SPEC, GET_SPEC, LIKE_SET_SPEC, SAVE_SET_SPEC, READ_SPEC,
    RELATED_LIST_SPEC, STATUS_SPEC, REPLIES_LIST_SPEC, REF_RESOLVE_SPEC,
)
BINDINGS = declared_bindings(*SPECS)

__all__ = ["BINDINGS", "POST", "SPECS"]
