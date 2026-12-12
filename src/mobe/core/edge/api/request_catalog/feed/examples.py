"""Examples for the organisation feed (GUI rework C, declared only).

Decision notes (C-methods §2.3, 2026-12-08): the release group story goes on.
alice shared worker's second recap to her organisation ``group-mobe-dev``
(space ``space-mobe-dev``); she and bob like it, and worker answered the card
in the group.  bob, another member of the organisation, shared two recaps of
his own direct conversation, the second continuing the first; alice saved the
first and has read neither.  alice cannot open bob's conversation.
``group-mobe-context`` is an organisation with no post yet, and
``group-other`` one this device has not joined.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet, ipc_errors

from ..conversations.group_examples import GROUP_ID
from ..conversations.recap.examples import (
    SHARED,
    SHARED_CARD,
    SHARED_ID,
    SHARED_POST_ID,
    WORKER,
)
from ..daemon.declared import empty, example_id, invalid_case, refused, success

ORG = "group-mobe-dev"
SPACE = "space-mobe-dev"
EMPTY_ORG = "group-mobe-context"
UNJOINED_ORG = "group-other"
ALICE = {"id": "user:alice", "kind": "user", "displayName": "alice"}
BOB = {"id": "user:bob", "kind": "user", "displayName": "bob"}
BOB_CONVERSATION = example_id("c", "bobdesign")
BOB_POST_ID = example_id("p", "bobdesign")
BOB_NEXT_ID = example_id("p", "bobdesignnext")
UNKNOWN_POST_ID = example_id("p", "unknown")
HIDDEN_POST_ID = example_id("p", "hidden")
OTHER_ORG_POST_ID = example_id("p", "elsewhere")
SUPERSEDED_ID = example_id("r", "releasefirst")
_SHARED_AT_MS = SHARED["createdAtMs"] + 5000
_ANSWER_ID = "2b4d6f8a-0c1e-5a3b-9d7f-4e6a8c0b2d1f"
_MENTION_ID = "8c0e2a4b-6d1f-5b3c-8e5a-7f9b1d3c5e0a"
_PUBLISH_KEY = "example-feed-publish-release-01"


def _ref(space: str, post_id: str) -> str:
    return f"mobe://{space}/feed/{post_id}"


def _post(post_id: str, **fields: object) -> dict:
    record = {
        "postId": post_id,
        "org": ORG,
        "spaceId": SPACE,
        "ref": _ref(SPACE, post_id),
        "parent": None,
        "likeCount": 0,
        "liked": False,
        "saved": False,
        "replyCount": 0,
        "unread": False,
    }
    record.update(fields)
    return record


def _bob_source(stem: str) -> dict:
    return {
        "conversationId": BOB_CONVERSATION, "kind": "direct", "title": None,
        "recapId": example_id("r", stem), "recapMessageId": f"card-{stem}",
        "openable": False, "canReply": False,
    }


RELEASE_POST = _post(
    SHARED_POST_ID,
    publisher=ALICE,
    source={
        "conversationId": GROUP_ID, "kind": "group", "title": "release", "recapId": SHARED_ID,
        "recapMessageId": SHARED_CARD, "openable": True, "canReply": True,
    },
    summary=SHARED["summary"],
    tags=list(SHARED["tags"]),
    createdAtMs=_SHARED_AT_MS,
    likeCount=2,
    liked=True,
    replyCount=1,
)
BOB_POST = _post(
    BOB_POST_ID,
    publisher=BOB,
    source=_bob_source("bobdesign"),
    summary="bob's agent drafted the settings page layout.",
    tags=["design"],
    createdAtMs=_SHARED_AT_MS - 600000,
    saved=True,
    unread=True,
)
BOB_NEXT = _post(
    BOB_NEXT_ID,
    publisher=BOB,
    source=_bob_source("bobdesignnext"),
    summary="bob's agent split the settings page into three sections.",
    tags=["design"],
    createdAtMs=_SHARED_AT_MS + 600000,
    parent={"postId": BOB_POST_ID, "summary": BOB_POST["summary"]},
    unread=True,
)
_FRESH = {**RELEASE_POST, "likeCount": 0, "liked": False, "replyCount": 0}
_ANSWER = {
    "messageId": _ANSWER_ID, "from": WORKER, "message": "the v1.4.0 tag is pushed",
    "createdAtMs": _SHARED_AT_MS + 60000,
    "replyTo": {"messageId": SHARED_CARD, "authorName": "worker", "excerpt": SHARED["summary"]},
}
_RELEASE_REF = {"postId": SHARED_POST_ID, "summary": SHARED["summary"]}
_ORG_NOT_JOINED = (ipc_errors.ORG_SPACE_NOT_JOINED, "this device has not joined the organisation's space",
                   {"org": UNJOINED_ORG})


def _page(key: str, items: list, **extra: object) -> dict:
    return {key: items, **extra, "nextCursor": None}


EXAMPLES = (
    MethodExampleSet(
        method="feed.publish",
        cases=(
            success(
                "share-recap", "alice shares worker's newest recap of the release group",
                {"conversationId": GROUP_ID, "recapId": SHARED_ID, "idempotencyKey": _PUBLISH_KEY},
                {"post": _FRESH, "alreadyPublished": False, "operationId": _PUBLISH_KEY, "replayed": False},
            ),
            success(
                "already-shared", "the recap was shared before; the answer is that post",
                {"conversationId": GROUP_ID, "recapId": SHARED_ID, "org": ORG,
                 "idempotencyKey": "example-feed-publish-release-02"},
                {"post": RELEASE_POST, "alreadyPublished": True,
                 "operationId": "example-feed-publish-release-02", "replayed": False},
            ),
            invalid_case(
                "missing-key", "a share is keyed",
                {"conversationId": GROUP_ID, "recapId": SHARED_ID}, "idempotencyKey is required",
            ),
            refused(
                "superseded", "only the newest recap can be shared",
                {"conversationId": GROUP_ID, "recapId": SUPERSEDED_ID,
                 "idempotencyKey": "example-feed-publish-release-03"},
                "RECAP_SUPERSEDED", "a newer recap replaced this one",
                {"recapId": SUPERSEDED_ID, "supersededBy": SHARED_ID},
            ),
        ),
        empty_not_applicable="a share answers the post; there is no empty answer",
    ),
    MethodExampleSet(
        method="feed.list",
        cases=(
            success("all-posts", "every post of the current organisation, newest first",
                    {"list": "all", "limit": 20},
                    _page("posts", [BOB_NEXT, RELEASE_POST, BOB_POST], total=3)),
            success("liked", "the posts alice likes", {"list": "liked"},
                    _page("posts", [RELEASE_POST], total=1)),
            success("saved", "the posts alice saved", {"list": "saved"},
                    _page("posts", [BOB_POST], total=1)),
            success("by-tag", "the posts tagged design, ten a page",
                    {"list": "all", "tag": "design", "limit": 10},
                    _page("posts", [BOB_NEXT, BOB_POST], total=2)),
            success("by-conversation", "the posts shared from the release group, five a page",
                    {"list": "all", "conversationId": GROUP_ID, "limit": 5},
                    _page("posts", [RELEASE_POST], total=1)),
            empty("no-posts", "nobody shared to this organisation yet", {"org": EMPTY_ORG},
                  _page("posts", [], total=0), "a new organisation has no post"),
            invalid_case("unknown-list", "list is all, liked or saved", {"list": "mine"},
                         "list is not one of the declared values"),
            refused("not-joined", "the organisation's space is not joined on this device",
                    {"org": UNJOINED_ORG}, *_ORG_NOT_JOINED),
            refused("tag-and-conversation", "tag and conversationId cannot be combined",
                    {"org": ORG, "tag": "design", "conversationId": GROUP_ID}, ipc_errors.INVALID_ARGUMENT,
                    "tag and conversationId are exclusive",
                    {"field": "conversationId", "reason": "exclusive with tag"}),
        ),
    ),
    MethodExampleSet(
        method="feed.get",
        cases=(
            success("release-post", "one post", {"postId": SHARED_POST_ID}, {"post": RELEASE_POST}),
            invalid_case("not-a-post-id", "a post id is p. and 26 base32 characters",
                         {"postId": "post-1"}, "postId does not match the declared pattern"),
            refused("unknown-post", "no readable post has this id", {"postId": UNKNOWN_POST_ID},
                    "FEED_POST_NOT_FOUND", "no readable post has this id", {"postId": UNKNOWN_POST_ID}),
            refused("hidden-post", "the post's space is one alice cannot read", {"postId": HIDDEN_POST_ID},
                    "FEED_POST_FORBIDDEN", "the caller cannot read this post", {"postId": HIDDEN_POST_ID}),
        ),
        empty_not_applicable="a read of one post answers it or refuses",
    ),
    MethodExampleSet(
        method="feed.like.set",
        cases=(
            success("like", "alice likes bob's post", {"postId": BOB_POST_ID, "liked": True},
                    {"postId": BOB_POST_ID, "liked": True, "likeCount": 1}),
            success("unlike", "alice takes back her like", {"postId": SHARED_POST_ID, "liked": False},
                    {"postId": SHARED_POST_ID, "liked": False, "likeCount": 1}),
            invalid_case("not-a-boolean", "liked is true or false",
                         {"postId": BOB_POST_ID, "liked": "yes"}, "liked is not of type 'boolean'"),
            refused("unknown-post", "no readable post has this id",
                    {"postId": UNKNOWN_POST_ID, "liked": True},
                    "FEED_POST_NOT_FOUND", "no readable post has this id", {"postId": UNKNOWN_POST_ID}),
        ),
        empty_not_applicable="a like answers the post's new state",
    ),
    MethodExampleSet(
        method="feed.save.set",
        cases=(
            success("save", "alice saves the release post", {"postId": SHARED_POST_ID, "saved": True},
                    {"postId": SHARED_POST_ID, "saved": True}),
            success("unsave", "alice drops bob's post from her saved list",
                    {"postId": BOB_POST_ID, "saved": False}, {"postId": BOB_POST_ID, "saved": False}),
            invalid_case("missing-saved", "saved is required", {"postId": SHARED_POST_ID},
                         "saved is required"),
            refused("unknown-post", "no readable post has this id",
                    {"postId": UNKNOWN_POST_ID, "saved": True},
                    "FEED_POST_NOT_FOUND", "no readable post has this id", {"postId": UNKNOWN_POST_ID}),
        ),
        empty_not_applicable="a save answers the post's new state",
    ),
    MethodExampleSet(
        method="feed.read",
        cases=(
            success("read-posts", "alice opens the feed and sees bob's two posts",
                    {"postIds": [BOB_NEXT_ID, BOB_POST_ID]},
                    {"clearedPostIds": [BOB_NEXT_ID, BOB_POST_ID], "clearedMessageIds": []}),
            success("read-comment", "the release post, read before, and worker's comment on it",
                    {"postIds": [SHARED_POST_ID], "messageIds": [_ANSWER_ID]},
                    {"clearedPostIds": [], "clearedMessageIds": [_ANSWER_ID]}),
            empty("already-read", "the release post was read before", {"postIds": [SHARED_POST_ID]},
                  {"clearedPostIds": [], "clearedMessageIds": []},
                  "reading what is already read clears nothing"),
            invalid_case("empty-list", "a list holds at least one id", {"postIds": []},
                         "postIds is too short"),
            refused("no-ids", "a read names at least one post or message", {},
                    ipc_errors.INVALID_ARGUMENT, "postIds or messageIds is required",
                    {"field": "postIds", "reason": "postIds or messageIds is required"}),
        ),
    ),
    MethodExampleSet(
        method="feed.related.list",
        cases=(
            success("replies-and-mentions", "worker answered alice's post and mentioned her", {},
                    _page("items", [
                        {"eventId": "related-answer", "kind": "reply", "from": WORKER,
                         "messageId": _ANSWER_ID, "excerpt": "the v1.4.0 tag is pushed",
                         "atMs": _SHARED_AT_MS + 60000, "unread": True, "post": _RELEASE_REF},
                        {"eventId": "related-mention", "kind": "mention", "from": WORKER,
                         "messageId": _MENTION_ID, "excerpt": "@alice the notes are drafted",
                         "atMs": _SHARED_AT_MS + 30000, "unread": False, "post": _RELEASE_REF},
                    ])),
            empty("nothing-related", "nobody answered or mentioned alice here", {"org": EMPTY_ORG},
                  _page("items", []), "an organisation with no post has no related event"),
            invalid_case("zero-limit", "limit is at least 1", {"limit": 0}, "limit is less than 1"),
            refused("not-joined", "the organisation's space is not joined on this device",
                    {"org": UNJOINED_ORG}, *_ORG_NOT_JOINED),
        ),
    ),
    MethodExampleSet(
        method="feed.status",
        cases=(
            success("news", "one unread related event and unread posts", {},
                    {"relatedUnread": 1, "hasUnreadPosts": True}),
            empty("quiet", "nothing new in this organisation", {"org": EMPTY_ORG},
                  {"relatedUnread": 0, "hasUnreadPosts": False}, "an organisation with no post is quiet"),
            invalid_case("empty-org", "org is a non-empty name", {"org": ""}, "org is too short"),
            refused("not-joined", "the organisation's space is not joined on this device",
                    {"org": UNJOINED_ORG}, *_ORG_NOT_JOINED),
        ),
    ),
    MethodExampleSet(
        method="feed.replies.list",
        cases=(
            success("release-comments", "worker's answer to the card", {"postId": SHARED_POST_ID},
                    _page("replies", [_ANSWER])),
            empty("no-comments", "the release post just after alice shared it", {"postId": SHARED_POST_ID},
                  _page("replies", []), "a post nobody answered has no comment"),
            invalid_case("missing-post", "postId is required", {}, "postId is required"),
            refused("hidden-post", "the post's space is one alice cannot read", {"postId": HIDDEN_POST_ID},
                    "FEED_POST_FORBIDDEN", "the caller cannot read this post", {"postId": HIDDEN_POST_ID}),
            refused("not-member", "alice reads bob's post but is not in the conversation it came from",
                    {"postId": BOB_POST_ID}, ipc_errors.CONVERSATION_NOT_MEMBER,
                    "the caller is not a current member of this conversation",
                    {"conversationId": BOB_CONVERSATION}),
        ),
    ),
    MethodExampleSet(
        method="feed.ref.resolve",
        cases=(
            success("same-organisation", "a link to the release post",
                    {"ref": _ref(SPACE, SHARED_POST_ID)},
                    {"postId": SHARED_POST_ID, "org": ORG, "spaceId": SPACE}),
            success("other-organisation", "a link to a post of group-other-dev, another organisation of alice's",
                    {"ref": _ref("space-other-dev", OTHER_ORG_POST_ID)},
                    {"postId": OTHER_ORG_POST_ID, "org": "group-other-dev", "spaceId": "space-other-dev"}),
            invalid_case("empty-ref", "ref is a non-empty string", {"ref": ""}, "ref is too short"),
            refused("not-a-feed-ref", "a web address is not a mobe feed reference",
                    {"ref": "https://example.com/post/1"},
                    ipc_errors.FEED_REF_INVALID, "the reference is not a mobe feed reference",
                    {"ref": "https://example.com/post/1"}),
            refused("hidden-post", "the referenced post's space is one alice cannot read",
                    {"ref": _ref(SPACE, HIDDEN_POST_ID)},
                    "FEED_POST_FORBIDDEN", "the caller cannot read this post", {"postId": HIDDEN_POST_ID}),
        ),
        empty_not_applicable="a reference resolves to one post or is refused",
    ),
)

__all__ = ["BOB", "EXAMPLES", "ORG", "SPACE"]
