"""Examples for the conversation-backed feed (feed/recap #746, declared only).

Decision notes (feed/recap slice 4a commit 2, 2026-12-13):

- One coherent demo world with ``conversations/group_examples.py`` and
  ``conversations/blocks/examples.py``:
  1. The release group ``GROUP_ID`` (org ``group-mobe-dev``) holds worker's
     published recap block ``RECAP_PUBLISHED_ID`` (published by alice, liked by
     alice and bob, with worker's reply ``_ANSWER_ID``) and alice's draft recap
     block ``RECAP_DRAFT_ID`` (unpublished).
  2. Alice's direct conversation ``DIRECT_ID`` with worker holds a published
     design recap block ``DIRECT_RECAP_ID`` (saved by alice, unread).
  3. Every visible feed item belongs to a conversation alice can read.
     ``HIDDEN_CONVERSATION_ID`` is another conversation alice is not a member
     of, demonstrating ``CONVERSATION_NOT_MEMBER`` refusals.
- Every example is chosen by its own params in the Contract Mock without
  needing ``BY_NAME_ONLY``.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet, ipc_errors

from ...conversations.blocks.examples import ASKED_MESSAGE_ID, UNKNOWN_BLOCK
from ...conversations.group_examples import (
    GROUP_ID,
    OPERATOR,
    RECAP_DRAFT_AT_MS,
    RECAP_DRAFT_ID,
    RECAP_PUBLISHED_AT_MS,
    RECAP_PUBLISHED_ID,
    WORKER_ID,
)
from ...daemon.declared import empty, example_id, invalid_case, refused, success

ORG = "group-mobe-dev"
EMPTY_ORG = "group-mobe-context"
UNJOINED_ORG = "group-other"
DIRECT_ID = "c.conversationoneaaaaaaaaaaa"
HIDDEN_CONVERSATION_ID = example_id("g", "hiddenfeed")
DIRECT_RECAP_ID = "recap-direct-design-01"
HIDDEN_BLOCK_ID = "recap-hidden-01"

ALICE = {"id": OPERATOR, "kind": "user", "displayName": "alice"}
WORKER = {"id": WORKER_ID, "kind": "agent", "displayName": "worker"}

_RELEASE_BODY = "worker cut the release branch and is tagging it at alice's request."
_DIRECT_BODY = "worker drafted the settings page layout and split it into three sections."
_PUBLISHED_AT_MS = RECAP_PUBLISHED_AT_MS + 5000
_DIRECT_AT_MS = RECAP_PUBLISHED_AT_MS + 600000
_ANSWER_ID = "2b4d6f8a-0c1e-5a3b-9d7f-4e6a8c0b2d1f"
_MENTION_ID = "8c0e2a4b-6d1f-5b3c-8e5a-7f9b1d3c5e0a"


def _ref(conversation_id: str, block_id: str) -> str:
    return f"mobe://feed/{conversation_id}/{block_id}"


def _item(conversation_id: str, block_id: str, **fields: object) -> dict:
    record = {
        "conversationId": conversation_id,
        "blockId": block_id,
        "ref": _ref(conversation_id, block_id),
        "conversationKind": "group",
        "conversationTitle": "release",
        "org": ORG,
        "canReply": True,
        "author": WORKER,
        "tags": [],
        "editedAtMs": None,
        "publishedBy": ALICE,
        "canUnpublish": True,
        "likeCount": 0,
        "liked": False,
        "saved": False,
        "replyCount": 0,
        "unread": False,
    }
    record.update(fields)
    return record


RELEASE_ITEM = _item(
    GROUP_ID,
    RECAP_PUBLISHED_ID,
    message=_RELEASE_BODY,
    tags=["release", "tagging"],
    createdAtMs=RECAP_PUBLISHED_AT_MS,
    editedAtMs=RECAP_PUBLISHED_AT_MS + 2000,
    publishedAtMs=_PUBLISHED_AT_MS,
    likeCount=2,
    liked=True,
    replyCount=1,
)
GUEST_ITEM = {
    **RELEASE_ITEM,
    "remoteOnly": True,
    "remoteSource": "group",
    "canReply": False,
    "canUnpublish": False,
    "liked": False,
    "likeCount": 0,
}
DIRECT_ITEM = _item(
    DIRECT_ID,
    DIRECT_RECAP_ID,
    conversationKind="direct",
    conversationTitle=None,
    org=None,
    message=_DIRECT_BODY,
    tags=["design"],
    createdAtMs=_DIRECT_AT_MS - 10000,
    editedAtMs=None,
    publishedAtMs=_DIRECT_AT_MS,
    saved=True,
    unread=True,
)
_ANSWER = {
    "messageId": _ANSWER_ID,
    "from": WORKER,
    "message": "the v1.4.0 tag is pushed",
    "createdAtMs": _PUBLISHED_AT_MS + 60000,
    "replyTo": {
        "messageId": RECAP_PUBLISHED_ID,
        "authorName": "worker",
        "excerpt": _RELEASE_BODY,
    },
}
_ORG_NOT_JOINED = (
    ipc_errors.ORG_SPACE_NOT_JOINED,
    "this device has not joined the organisation's space",
    {"org": UNJOINED_ORG},
)


def _page(key: str, items: list, **extra: object) -> dict:
    return {key: items, **extra, "nextCursor": None}


EXAMPLES = (
    MethodExampleSet(
        method="feed.blocks.publish",
        cases=(
            success(
                "publish-draft",
                "alice publishes her draft recap block in the release group",
                {"conversationId": GROUP_ID, "blockId": RECAP_DRAFT_ID, "published": True},
                {
                    "conversationId": GROUP_ID,
                    "blockId": RECAP_DRAFT_ID,
                    "published": True,
                    "publishedBy": ALICE,
                    "publishedAtMs": RECAP_DRAFT_AT_MS + 5000,
                },
            ),
            success(
                "unpublish-release",
                "alice unpublishes worker's recap block from the feed while keeping it in chat",
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID, "published": False},
                {
                    "conversationId": GROUP_ID,
                    "blockId": RECAP_PUBLISHED_ID,
                    "published": False,
                    "publishedBy": None,
                    "publishedAtMs": None,
                },
            ),
            invalid_case(
                "missing-published",
                "published is required",
                {"conversationId": GROUP_ID, "blockId": RECAP_DRAFT_ID},
                "published is required",
            ),
            refused(
                "not-publishable",
                "ordinary message blocks cannot be published to the feed",
                {"conversationId": GROUP_ID, "blockId": ASKED_MESSAGE_ID, "published": True},
                ipc_errors.BLOCK_NOT_PUBLISHABLE,
                "only recap blocks can be published to the feed",
                {"conversationId": GROUP_ID, "blockId": ASKED_MESSAGE_ID},
            ),
            refused(
                "unknown-block",
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK, "published": True},
                ipc_errors.BLOCK_NOT_FOUND,
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
            ),
        ),
        empty_not_applicable="toggling publish state returns the block's publish state or refuses",
    ),
    MethodExampleSet(
        method="feed.blocks.recover",
        cases=(
            success(
                "all-items", "the owner's combined publication view", {"limit": 20},
                _page("items", [{**DIRECT_ITEM, "remoteOnly": False}, {**RELEASE_ITEM, "remoteOnly": False}],
                      total=2, state="complete", ticket="complete-read"),
            ),
            empty(
                "no-items", "no published items after all sources responded", {"org": EMPTY_ORG},
                _page("items", [], total=0, state="complete", ticket="empty-read"),
                "an authorized empty result is distinct from a pending read",
            ),
            invalid_case("invalid-limit", "page size must be positive", {"limit": 0}, "invalid page size"),
            refused("not-joined", "the organization has not been joined", {"org": UNJOINED_ORG}, *_ORG_NOT_JOINED),
        ),
    ),
    MethodExampleSet(
        method="feed.blocks.list",
        cases=(
            success(
                "all-items",
                "every published recap block across alice's readable conversations, newest first",
                {"list": "all", "limit": 20},
                _page("items", [DIRECT_ITEM, RELEASE_ITEM], total=2),
            ),
            success(
                "liked",
                "the published recap blocks alice likes",
                {"list": "liked"},
                _page("items", [RELEASE_ITEM], total=1),
            ),
            success(
                "saved",
                "the published recap blocks alice saved",
                {"list": "saved"},
                _page("items", [DIRECT_ITEM], total=1),
            ),
            success(
                "by-tag",
                "the published recap blocks tagged design, ten a page",
                {"list": "all", "tag": "design", "limit": 10},
                _page("items", [DIRECT_ITEM], total=1),
            ),
            success(
                "by-conversation",
                "the published recap blocks from the release group, five a page",
                {"list": "all", "conversationId": GROUP_ID, "limit": 5},
                _page("items", [RELEASE_ITEM], total=1),
            ),
            success(
                "guest-group", "a confirmed publication in a shared root group", {"conversationId": GROUP_ID, "org": ORG},
                _page("items", [GUEST_ITEM], total=1),
            ),
            success(
                "pending-group", "another group is awaiting publication confirmation", {"list": "all", "limit": 1},
                _page("items", [DIRECT_ITEM], total=1, partial=True),
            ),
            empty(
                "no-items",
                "no published recap block in this organisation yet",
                {"org": EMPTY_ORG},
                _page("items", [], total=0),
                "an organisation with no published recap block has an empty feed",
            ),
            invalid_case(
                "unknown-list",
                "list is all, liked or saved",
                {"list": "mine"},
                "list is not one of the declared values",
            ),
            refused(
                "not-joined",
                "the organisation's space is not joined on this device",
                {"org": UNJOINED_ORG},
                *_ORG_NOT_JOINED,
            ),
            refused(
                "tag-and-conversation",
                "tag and conversationId cannot be combined",
                {"org": ORG, "tag": "design", "conversationId": GROUP_ID},
                ipc_errors.INVALID_ARGUMENT,
                "tag and conversationId are exclusive",
                {"field": "conversationId", "reason": "exclusive with tag"},
            ),
        ),
    ),
    MethodExampleSet(
        method="feed.blocks.get",
        cases=(
            success(
                "release-recap",
                "one published recap block from the release group",
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID},
                {"item": RELEASE_ITEM},
            ),
            success(
                "direct-recap",
                "one published recap block from alice's direct chat with worker",
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID},
                {"item": DIRECT_ITEM},
            ),
            invalid_case(
                "malformed-conversation-id",
                "conversationId must be a c. or g. id",
                {"conversationId": "not-a-conv", "blockId": RECAP_PUBLISHED_ID},
                "conversationId does not match the declared pattern",
            ),
            refused(
                "unknown-block",
                "no published recap block with this id exists in the conversation",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
                ipc_errors.BLOCK_NOT_FOUND,
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
            ),
            refused(
                "not-member",
                "alice is not a member of the conversation that holds this block",
                {"conversationId": HIDDEN_CONVERSATION_ID, "blockId": HIDDEN_BLOCK_ID},
                ipc_errors.CONVERSATION_NOT_MEMBER,
                "the caller is not a current member of this conversation",
                {"conversationId": HIDDEN_CONVERSATION_ID},
            ),
        ),
        empty_not_applicable="reading one published recap block returns it or refuses",
    ),
    MethodExampleSet(
        method="feed.blocks.like.set",
        cases=(
            success(
                "like",
                "alice likes the direct design recap block",
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "liked": True},
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "liked": True, "likeCount": 1},
            ),
            success(
                "unlike",
                "alice removes her like on the release recap block",
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID, "liked": False},
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID, "liked": False, "likeCount": 1},
            ),
            invalid_case(
                "not-a-boolean",
                "liked is true or false",
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "liked": "yes"},
                "liked is not of type 'boolean'",
            ),
            refused(
                "unknown-block",
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK, "liked": True},
                ipc_errors.BLOCK_NOT_FOUND,
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
            ),
        ),
        empty_not_applicable="a like answers the block's new like state",
    ),
    MethodExampleSet(
        method="feed.blocks.save.set",
        cases=(
            success(
                "save",
                "alice saves the release recap block",
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID, "saved": True},
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID, "saved": True},
            ),
            success(
                "unsave",
                "alice removes the direct design recap block from her saved list",
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "saved": False},
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "saved": False},
            ),
            invalid_case(
                "missing-saved",
                "saved is required",
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID},
                "saved is required",
            ),
            refused(
                "unknown-block",
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK, "saved": True},
                ipc_errors.BLOCK_NOT_FOUND,
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
            ),
        ),
        empty_not_applicable="a save answers the block's new save state",
    ),
    MethodExampleSet(
        method="feed.blocks.read",
        cases=(
            success(
                "read-blocks",
                "alice opens the feed and marks the unread direct recap block read",
                {"items": [{"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID}]},
                {"cleared": [{"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID}]},
            ),
            success(
                "read-comment",
                "alice marks the release recap and worker's reply read together",
                {
                    "items": [
                        {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID},
                        {"conversationId": GROUP_ID, "blockId": _ANSWER_ID},
                    ],
                },
                {"cleared": [{"conversationId": GROUP_ID, "blockId": _ANSWER_ID}]},
            ),
            empty(
                "already-read",
                "the release recap block was already read",
                {"items": [{"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID}]},
                {"cleared": []},
                "reading a block that is already read clears nothing",
            ),
            invalid_case(
                "empty-list",
                "items holds at least one block reference",
                {"items": []},
                "items is too short",
            ),
        ),
        domain_errors_not_applicable="already-read items clear nothing and invalid feed references are rejected as invalid params",
    ),
    MethodExampleSet(
        method="feed.blocks.related.list",
        cases=(
            success(
                "replies-and-mentions",
                "worker replied to the release recap block and mentioned alice",
                {},
                _page("items", [
                    {
                        "eventId": "related-answer",
                        "kind": "reply",
                        "from": WORKER,
                        "conversationId": GROUP_ID,
                        "blockId": RECAP_PUBLISHED_ID,
                        "blockExcerpt": _RELEASE_BODY,
                        "messageId": _ANSWER_ID,
                        "excerpt": "the v1.4.0 tag is pushed",
                        "atMs": _PUBLISHED_AT_MS + 60000,
                        "unread": True,
                    },
                    {
                        "eventId": "related-mention",
                        "kind": "mention",
                        "from": WORKER,
                        "conversationId": GROUP_ID,
                        "blockId": RECAP_PUBLISHED_ID,
                        "blockExcerpt": _RELEASE_BODY,
                        "messageId": _MENTION_ID,
                        "excerpt": "@alice the notes are drafted",
                        "atMs": _PUBLISHED_AT_MS + 30000,
                        "unread": False,
                    },
                ]),
            ),
            empty(
                "nothing-related",
                "nobody answered or mentioned alice here",
                {"org": EMPTY_ORG},
                _page("items", []),
                "an organisation with no published recap has no related event",
            ),
            invalid_case("zero-limit", "limit is at least 1", {"limit": 0}, "limit is less than 1"),
            refused(
                "not-joined",
                "the organisation's space is not joined on this device",
                {"org": UNJOINED_ORG},
                *_ORG_NOT_JOINED,
            ),
        ),
    ),
    MethodExampleSet(
        method="feed.blocks.status",
        cases=(
            success(
                "news",
                "one unread related event and unread published recap blocks",
                {},
                {"relatedUnread": 1, "hasUnreadPosts": True},
            ),
            empty(
                "quiet",
                "nothing new in this organisation",
                {"org": EMPTY_ORG},
                {"relatedUnread": 0, "hasUnreadPosts": False},
                "an organisation with no published recap is quiet",
            ),
            invalid_case("empty-org", "org is a non-empty name", {"org": ""}, "org is too short"),
            refused(
                "not-joined",
                "the organisation's space is not joined on this device",
                {"org": UNJOINED_ORG},
                *_ORG_NOT_JOINED,
            ),
        ),
    ),
    MethodExampleSet(
        method="feed.blocks.replies.list",
        cases=(
            success(
                "release-comments",
                "worker's reply to the release recap block",
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID},
                _page("replies", [_ANSWER]),
            ),
            empty(
                "no-comments",
                "the direct design recap block has no replies yet",
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID},
                _page("replies", []),
                "a recap block nobody replied to has no comments",
            ),
            invalid_case(
                "missing-block",
                "blockId is required",
                {"conversationId": GROUP_ID},
                "blockId is required",
            ),
            refused(
                "unknown-block",
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
                ipc_errors.BLOCK_NOT_FOUND,
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
            ),
            refused(
                "not-member",
                "alice is not a member of the conversation that holds this block",
                {"conversationId": HIDDEN_CONVERSATION_ID, "blockId": HIDDEN_BLOCK_ID},
                ipc_errors.CONVERSATION_NOT_MEMBER,
                "the caller is not a current member of this conversation",
                {"conversationId": HIDDEN_CONVERSATION_ID},
            ),
        ),
    ),
    MethodExampleSet(
        method="feed.blocks.ref.resolve",
        cases=(
            success(
                "group-recap",
                "a feed link to the release group recap block",
                {"ref": _ref(GROUP_ID, RECAP_PUBLISHED_ID)},
                {"conversationId": GROUP_ID, "blockId": RECAP_PUBLISHED_ID, "org": ORG},
            ),
            success(
                "direct-recap",
                "a feed link to the direct chat recap block",
                {"ref": _ref(DIRECT_ID, DIRECT_RECAP_ID)},
                {"conversationId": DIRECT_ID, "blockId": DIRECT_RECAP_ID, "org": None},
            ),
            invalid_case("empty-ref", "ref is a non-empty string", {"ref": ""}, "ref is too short"),
            refused(
                "not-a-feed-ref",
                "a web address is not a mobe feed reference",
                {"ref": "https://example.com/feed/1"},
                ipc_errors.FEED_REF_INVALID,
                "the reference is not a mobe feed reference",
                {"ref": "https://example.com/feed/1"},
            ),
            refused(
                "not-member",
                "the referenced conversation is one alice cannot read",
                {"ref": _ref(HIDDEN_CONVERSATION_ID, HIDDEN_BLOCK_ID)},
                ipc_errors.CONVERSATION_NOT_MEMBER,
                "the caller is not a current member of this conversation",
                {"conversationId": HIDDEN_CONVERSATION_ID},
            ),
        ),
        empty_not_applicable="a reference resolves to one block or is refused",
    ),
)

__all__ = ["DIRECT_ID", "DIRECT_RECAP_ID", "EXAMPLES", "ORG"]
