"""Examples for conversation block edit and publish whitelist methods (#746).

Decision notes (feed/recap slice 4a commit 2, 2026-12-13):

- Coherent with the release group demo world (``group_examples``): alice
  owns ``g.5nwm5tv7i6fkxiryphjufinzvu`` with worker and reviewer.  worker
  authored the published recap block ``RECAP_PUBLISHED_ID`` and alice
  authored her draft recap block ``RECAP_DRAFT_ID`` and her ordinary message
  ``_ASKED``.
- Every example is selectable by its own params in the Contract Mock without
  needing ``BY_NAME_ONLY``.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet, ipc_errors

from ...daemon.declared import invalid_case, refused, success
from ..group_examples import (
    GROUP_ID,
    RECAP_DRAFT_AT_MS,
    RECAP_DRAFT_ID,
    RECAP_PUBLISHED_ID,
    REVIEWER_ID,
    WORKER_ID,
)

DIRECT_ID = "c.conversationoneaaaaaaaaaaa"
UNKNOWN_GROUP = "g.unknowngroupaaaaaaaaaaaaaa"
UNKNOWN_BLOCK = "missing-block-0001"
ASKED_MESSAGE_ID = "9d8a1d0a-a425-54aa-aa4e-cf4181c07c44"

EXAMPLES = (
    MethodExampleSet(
        method="conversations.block.edit",
        cases=(
            success(
                "edit-draft-recap",
                "alice edits her own draft recap block body and tags",
                {
                    "conversationId": GROUP_ID,
                    "blockId": RECAP_DRAFT_ID,
                    "message": "reviewer rejoined the release group after verification.",
                    "tags": ["release", "members"],
                },
                {
                    "conversationId": GROUP_ID,
                    "blockId": RECAP_DRAFT_ID,
                    "kind": "recap",
                    "message": "reviewer rejoined the release group after verification.",
                    "tags": ["release", "members"],
                    "editedAtMs": RECAP_DRAFT_AT_MS + 15000,
                },
            ),
            success(
                "edit-ordinary-message",
                "alice edits her own ordinary message in the release group",
                {
                    "conversationId": GROUP_ID,
                    "blockId": ASKED_MESSAGE_ID,
                    "message": "please cut and verify the release branch",
                },
                {
                    "conversationId": GROUP_ID,
                    "blockId": ASKED_MESSAGE_ID,
                    "kind": "message",
                    "message": "please cut and verify the release branch",
                    "editedAtMs": RECAP_DRAFT_AT_MS + 20000,
                },
            ),
            invalid_case(
                "malformed-conversation-id",
                "conversationId must be a c. or g. id",
                {"conversationId": "release", "blockId": RECAP_DRAFT_ID, "message": "updated"},
                "conversationId does not match the declared pattern",
            ),
            refused(
                "not-author",
                "even the conversation owner cannot edit another member's block",
                {
                    "conversationId": GROUP_ID,
                    "blockId": RECAP_PUBLISHED_ID,
                    "message": "owner attempted edit",
                },
                ipc_errors.CALLER_NOT_AUTHORIZED,
                "only the original author may edit this block",
            ),
            refused(
                "unknown-block",
                "this conversation has no block with this id",
                {
                    "conversationId": GROUP_ID,
                    "blockId": UNKNOWN_BLOCK,
                    "message": "updated",
                },
                ipc_errors.BLOCK_NOT_FOUND,
                "this conversation has no block with this id",
                {"conversationId": GROUP_ID, "blockId": UNKNOWN_BLOCK},
            ),
        ),
        empty_not_applicable="editing a block returns the updated block or refuses",
    ),
    MethodExampleSet(
        method="conversations.members.publish.set",
        cases=(
            success(
                "grant-worker",
                "alice grants worker permission to publish its own recaps in the release group",
                {"conversationId": GROUP_ID, "memberId": WORKER_ID, "canPublish": True},
                {"conversationId": GROUP_ID, "memberId": WORKER_ID, "canPublish": True},
            ),
            success(
                "revoke-reviewer",
                "alice revokes reviewer's publish whitelist entry in the release group",
                {"conversationId": GROUP_ID, "memberId": REVIEWER_ID, "canPublish": False},
                {"conversationId": GROUP_ID, "memberId": REVIEWER_ID, "canPublish": False},
            ),
            invalid_case(
                "missing-can-publish",
                "canPublish is required",
                {"conversationId": GROUP_ID, "memberId": WORKER_ID},
                "canPublish is required",
            ),
            refused(
                "unknown-group",
                "no readable conversation has this id",
                {"conversationId": UNKNOWN_GROUP, "memberId": WORKER_ID, "canPublish": True},
                ipc_errors.CONVERSATION_NOT_FOUND,
                "no readable conversation has this id",
                {"conversationId": UNKNOWN_GROUP},
            ),
        ),
        empty_not_applicable="setting publish permission returns the updated member flag or refuses",
    ),
)

__all__ = ["ASKED_MESSAGE_ID", "DIRECT_ID", "EXAMPLES", "UNKNOWN_BLOCK", "UNKNOWN_GROUP"]
