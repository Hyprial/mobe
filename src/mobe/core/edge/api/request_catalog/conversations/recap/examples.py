"""Examples for the conversation recap methods (GUI rework C, declared only).

Decision notes (C-methods §2.1, 2026-12-08):

- One story with the group examples: alice's group "release" with worker
  and reviewer.  worker wrote three recap cards into it.  The first, a draft
  over alice's "please cut the release", was replaced by the second, which
  covers worker's answer; alice shared the second.  The third is a draft
  over two newer messages.
- The direct conversation ``c.conversationone…`` has one new message, too
  few to summarise; ``c.defaultconversation…`` has a summary running.
- Over HTTP the caller is the owner, so the domain errors shown are the
  ones an owner can meet.
"""

from __future__ import annotations

from typing import Any

from mobe.kernel import MethodExampleSet, ipc_errors

from ...daemon.declared import empty, example_id, invalid_case, refused, success
from ..group_examples import CREATED_AT_MS, GROUP_ID, OPERATOR, WORKER_ID

DIRECT_ID = "c.conversationoneaaaaaaaaaaa"
RUNNING_ID = "c.defaultconversationaaaaaaa"
UNKNOWN_GROUP = "g.unknowngroupaaaaaaaaaaaaaa"
WORKER = {"id": WORKER_ID, "kind": "agent", "displayName": "worker"}
ALICE = {"id": OPERATOR, "kind": "user", "displayName": "alice"}
FIRST_ID = example_id("r", "releasefirst")
SHARED_ID = example_id("r", "releaseshared")
DRAFT_ID = example_id("r", "releasedraft")
SHARED_POST_ID = example_id("p", "releaseshared")
SHARED_CARD = "5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e"
SHARED_AT_MS = CREATED_AT_MS + 240000
_ASKED = "9d8a1d0a-a425-54aa-aa4e-cf4181c07c44"
_ANSWERED = "e92ae14b-dccb-57c9-ae32-6ec373320caa"
_REQUEST_KEY = "example-recap-release-0001"


def recap(**fields: Any) -> dict[str, Any]:
    record = {
        "conversationId": GROUP_ID,
        "author": WORKER,
        "tags": [],
        "state": "draft",
        "supersededBy": None,
        "publishedPostId": None,
        "publishedBy": None,
        "revision": 1,
    }
    record.update(fields)
    return record


FIRST = recap(
    recapId=FIRST_ID,
    anchorMessageId="0c7e9a2b-4d1f-5e3a-8b6c-1f2e3d4c5b6a",
    summary="alice asked worker to cut the release branch.",
    throughMessageId=_ASKED,
    state="superseded",
    supersededBy=SHARED_ID,
    createdAtMs=CREATED_AT_MS + 90000,
)
SHARED = recap(
    recapId=SHARED_ID,
    anchorMessageId=SHARED_CARD,
    summary="worker cut the release branch and is tagging it at alice's request.",
    tags=["release", "tagging"],
    throughMessageId=_ANSWERED,
    state="shared",
    publishedPostId=SHARED_POST_ID,
    publishedBy={"id": OPERATOR, "displayName": "alice", "self": True},
    revision=3,
    createdAtMs=SHARED_AT_MS,
)
DRAFT = recap(
    recapId=DRAFT_ID,
    anchorMessageId="7a3c5e1f-9b2d-5f4a-8c6e-2d4f6a8b0c1e",
    summary="reviewer was removed and added back to the release group.",
    throughMessageId="3e5a7c9b-1d2f-5a4c-8e6b-0f1a2b3c4d5e",
    createdAtMs=CREATED_AT_MS + 360000,
)

EXAMPLES = (
    MethodExampleSet(
        method="conversations.recaps.list",
        cases=(
            success(
                "release-recaps",
                "the release group's recaps, newest first: a draft, the shared one and the draft it replaced",
                {"conversationId": GROUP_ID},
                {"recaps": [DRAFT, SHARED, FIRST], "nextCursor": None},
            ),
            empty(
                "no-recaps",
                "nobody asked for a recap in this conversation",
                {"conversationId": DIRECT_ID},
                {"recaps": [], "nextCursor": None},
                "a conversation nobody asked to summarise has no recap",
            ),
            invalid_case(
                "not-a-conversation-id", "the id is neither a c. nor a g. id",
                {"conversationId": "release"}, "conversationId does not match the declared pattern",
            ),
            refused(
                "unknown-group", "no readable chat space holds this group",
                {"conversationId": UNKNOWN_GROUP}, ipc_errors.CONVERSATION_NOT_FOUND,
                "no readable conversation has this id", {"conversationId": UNKNOWN_GROUP},
            ),
        ),
    ),
    MethodExampleSet(
        method="conversations.recap.status",
        cases=(
            success(
                "can-summarize", "three valid messages arrived since the last recap",
                {"conversationId": GROUP_ID},
                {"canSummarize": True, "reason": None, "newMessageCount": 3, "running": None},
            ),
            success(
                "too-few-new-messages", "one new message is below the daemon's threshold",
                {"conversationId": DIRECT_ID},
                {"canSummarize": False, "reason": "too-few-new-messages", "newMessageCount": 1,
                 "running": None},
            ),
            success(
                "running", "worker is writing a recap that another request started",
                {"conversationId": RUNNING_ID},
                {"canSummarize": False, "reason": "running", "newMessageCount": 4,
                 "running": {"operationId": "example-recap-default-0001", "agent": WORKER}},
            ),
            invalid_case(
                "missing-conversation", "conversationId is required",
                {}, "conversationId is required",
            ),
            refused(
                "unknown-group", "no readable chat space holds this group",
                {"conversationId": UNKNOWN_GROUP}, ipc_errors.CONVERSATION_NOT_FOUND,
                "no readable conversation has this id", {"conversationId": UNKNOWN_GROUP},
            ),
        ),
        empty_not_applicable="status always describes the conversation; there is no empty answer",
    ),
    MethodExampleSet(
        method="conversations.recap.request",
        cases=(
            success(
                "accepted", "the daemon asks an agent of the group for a recap",
                {"conversationId": GROUP_ID, "idempotencyKey": _REQUEST_KEY},
                {"operationId": _REQUEST_KEY, "state": "accepted", "replayed": False},
            ),
            success(
                "joins-running", "a recap is already being written; the request joins it",
                {"conversationId": RUNNING_ID, "idempotencyKey": "example-recap-default-0002"},
                {"operationId": "example-recap-default-0002", "state": "running", "replayed": False},
            ),
            invalid_case(
                "short-key", "an idempotencyKey has at least 22 characters",
                {"conversationId": GROUP_ID, "idempotencyKey": "short"},
                "idempotencyKey is too short",
            ),
            refused(
                "too-few-new-messages", "one new message is below the daemon's threshold",
                {"conversationId": DIRECT_ID, "idempotencyKey": "example-recap-direct-00001"},
                "RECAP_NOT_READY", "the conversation cannot be summarised now",
                {"reason": "too-few-new-messages"},
            ),
        ),
        empty_not_applicable="a request is accepted, joined or refused; there is no empty answer",
    ),
    MethodExampleSet(
        method="conversations.recap.tags.add",
        cases=(
            success(
                "tag-draft", "alice tags the newest draft; the daemon drops the # and keeps the order",
                {"conversationId": GROUP_ID, "recapId": DRAFT_ID, "tags": ["#release", "members"],
                 "expectedRevision": 1},
                {"recap": {**DRAFT, "tags": ["release", "members"], "revision": 2}},
            ),
            invalid_case(
                "no-tags", "at least one tag is required",
                {"conversationId": GROUP_ID, "recapId": DRAFT_ID, "tags": [], "expectedRevision": 1},
                "tags is too short",
            ),
            refused(
                "already-shared", "a shared recap's tags are fixed",
                {"conversationId": GROUP_ID, "recapId": SHARED_ID, "tags": ["later"],
                 "expectedRevision": 3},
                "RECAP_ALREADY_SHARED", "the recap is shared; its tags are fixed",
                {"recapId": SHARED_ID, "publishedPostId": SHARED_POST_ID},
            ),
            refused(
                "superseded", "only the newest recap can be tagged",
                {"conversationId": GROUP_ID, "recapId": FIRST_ID, "tags": ["release"],
                 "expectedRevision": 1},
                "RECAP_SUPERSEDED", "a newer recap replaced this one",
                {"recapId": FIRST_ID, "supersededBy": SHARED_ID},
            ),
            refused(
                "stale-revision", "someone tagged the draft since the caller read it",
                {"conversationId": GROUP_ID, "recapId": DRAFT_ID, "tags": ["release"],
                 "expectedRevision": 0},
                "RECAP_REVISION_CONFLICT", "the recap changed since expectedRevision",
                {"recap": DRAFT},
            ),
        ),
        empty_not_applicable="a tag call answers the recap it changed; there is no empty answer",
    ),
)

__all__ = ["ALICE", "DIRECT_ID", "EXAMPLES", "SHARED", "SHARED_CARD", "SHARED_ID", "SHARED_POST_ID", "WORKER"]
