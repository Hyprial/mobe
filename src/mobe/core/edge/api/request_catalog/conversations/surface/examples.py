"""Examples for group read state, group title and direct lookup.

Decision notes (C-methods §2.2, 2026-12-08): the release group story of the
group examples.  alice last read her own post; worker's answer is unread.
Her default conversation with worker is ``c.defaultconversation…``.  She has no
conversation with reviewer.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet, ipc_errors

from ...daemon.declared import empty, invalid_case, refused, success
from ..group_examples import GROUP_ID, REVIEWER_ID, WORKER_ID

DEFAULT_ID = "c.defaultconversationaaaaaaa"
UNKNOWN_GROUP = "g.unknowngroupaaaaaaaaaaaaaa"
_POSTED = "177b169b-10bc-5b64-b466-385489614053"
_ANSWERED = "e92ae14b-dccb-57c9-ae32-6ec373320caa"
_DIRECT_LAST = "msg-conversation-1-reply"
_TITLE_KEY = "example-title-release-0001"

EXAMPLES = (
    MethodExampleSet(
        method="conversations.unread.list",
        cases=(
            success(
                "group", "the latest group reply is unread",
                {"conversationIds": [GROUP_ID]},
                {"items": [
                    {"conversationId": GROUP_ID, "unreadCount": 1, "lastReadMessageId": _POSTED,
                     "preview": {"messageId": _ANSWERED, "fromDisplayName": "worker",
                                 "excerpt": "tagged the release", "bodyOmitted": False}},
                ]},
            ),
            empty(
                "no-conversations", "the caller has no conversation yet",
                {}, {"items": []}, "a new owner has no conversation to count",
            ),
            invalid_case(
                "ids-not-a-list", "conversationIds is a list",
                {"conversationIds": GROUP_ID}, "conversationIds is not of type 'array'",
            ),
        ),
        domain_errors_not_applicable="ids the caller cannot read are left out of the answer, not refused",
    ),
    MethodExampleSet(
        method="conversations.read.mark",
        cases=(
            success(
                "read-through-answer", "alice reads the group through worker's answer",
                {"conversationId": GROUP_ID, "throughMessageId": _ANSWERED},
                {"conversationId": GROUP_ID, "unreadCount": 0, "lastReadMessageId": _ANSWERED},
            ),
            invalid_case(
                "missing-message", "throughMessageId is required",
                {"conversationId": GROUP_ID}, "throughMessageId is required",
            ),
            refused(
                "foreign-message", "the message belongs to another conversation",
                {"conversationId": GROUP_ID, "throughMessageId": _DIRECT_LAST},
                ipc_errors.MESSAGE_NOT_IN_CONVERSATION, "the message does not belong to this conversation",
                {"conversationId": GROUP_ID, "messageId": _DIRECT_LAST},
            ),
        ),
        empty_not_applicable="a mark answers the conversation's new count; there is no empty answer",
    ),
    MethodExampleSet(
        method="conversations.title.set",
        cases=(
            success(
                "rename-group", "alice renames the release group",
                {"conversationId": GROUP_ID, "title": "release 1.4", "idempotencyKey": _TITLE_KEY},
                {"conversationId": GROUP_ID, "title": "release 1.4", "operationId": _TITLE_KEY,
                 "replayed": False},
            ),
            invalid_case(
                "empty-title", "a title has at least one character",
                {"conversationId": GROUP_ID, "title": "", "idempotencyKey": _TITLE_KEY},
                "title is too short",
            ),
            refused(
                "unknown-group", "no readable chat space holds this group",
                {"conversationId": UNKNOWN_GROUP, "title": "release 1.4",
                 "idempotencyKey": "example-title-unknown-0001"},
                ipc_errors.CONVERSATION_NOT_FOUND, "no readable conversation has this id",
                {"conversationId": UNKNOWN_GROUP},
            ),
        ),
        empty_not_applicable="a rename answers the title it set; there is no empty answer",
    ),
    MethodExampleSet(
        method="conversations.find",
        cases=(
            success(
                "worker-by-id", "alice's default conversation with worker",
                {"target": WORKER_ID}, {"conversationId": DEFAULT_ID},
            ),
            success(
                "worker-by-name", "the name-form address finds the same conversation",
                {"target": "agent:alice:node:worker"}, {"conversationId": DEFAULT_ID},
            ),
            empty(
                "no-conversation-yet", "alice never wrote to reviewer",
                {"target": REVIEWER_ID}, {"conversationId": None},
                "the GUI starts the first conversation with message.send",
            ),
            success(
                "main-agent-no-conversation-yet",
                "the owner has not written to the device's main Agent mobe yet; "
                "conversationId is null and the GUI starts the first conversation "
                "with message.send",
                {"target": "agent:acme:node-1:mobe"}, {"conversationId": None},
            ),
            invalid_case(
                "empty-target", "target is a non-empty string",
                {"target": ""}, "target is too short",
            ),
            refused(
                "not-an-actor", "a target that names neither an agent nor a person",
                {"target": "release-notes"},
                ipc_errors.UNSUPPORTED_TARGET, "the target is not an agent or a person",
                {"target": "release-notes"},
            ),
        ),
    ),
)

__all__ = ["EXAMPLES"]
