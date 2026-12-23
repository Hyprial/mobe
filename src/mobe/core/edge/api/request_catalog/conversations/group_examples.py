"""Synthetic, schema-validated examples for the group conversation methods (slice GC2).

Decision notes (group chat design draft §3 "Examples", brief GC2 item 3):

- One world with the conversation examples (``examples``): the owner
  ``user:alice`` and her agent ``worker``, plus a second agent ``reviewer``.
  A group member is keyed by an ``a.`` id, so here the two agents carry the
  placeholder ids ``a.workeraaaaaaaaaaaaaaaaaaaa`` and
  ``a.revieweraaaaaaaaaaaaaaaaaa`` and their id-form addresses on the node
  ``node``.  The direct conversation examples keep the worker's name-form
  address ``agent:alice:node:worker`` unchanged (GUI tests and the Contract
  Mock read it): an agent has both spellings, and only the id form can be a
  group member.
- The group "release" is created by alice with worker and reviewer.
  Entries of one call are stamped one millisecond apart, so the members
  joined at successive milliseconds.
- Over HTTP the caller is always the owner, so ``CONVERSATION_NOT_MEMBER``
  and ``CALLER_NOT_AUTHORIZED`` (an agent caller) cannot be shown here; the
  domain-error cases show the refusals an owner can meet.
- Slice GC3: ``GROUP_HISTORY_CASES`` show the same group's history, joined to
  the ``conversations.history`` cases in ``examples``.  There is no group
  ``message.send`` case: the send's HTTP profile still requires ``to``, so
  an HTTP example of it would describe a call the HTTP host refuses.
- Slice GH: an HTTP client posts to the group with ``conversations.post``;
  its success case is alice's request "please tag the release" answering
  her earlier "please cut the release" (``_ASKED`` of the history case) and
  mentioning worker.  Its ``messageId`` is the group send formula over the
  example key and the group id.
- Slice GC6: the group methods tell one story at one instant, the one the
  reads (``get``, ``list`` with kinds, ``history``) answer: alice creates
  the group, asks "please cut the release", then posts "please tag the
  release" over HTTP (the ``conversations.post`` success, replying to her
  request and mentioning worker), and worker answers that post with its
  ordinary reply.  Each mutation's answer is true at its own later instant:
  alice then removes reviewer and adds it back.  Every id is the one the
  handlers mint for these params: the group id from the owner and the
  create key, the system entry ids from the group, the method, the caller
  and the key, the posts' ids by the group send formula (alice's request
  was posted with the key ``example-post-release-cut-01``), and worker's
  reply ``reply_message_id`` of its group row for the post (a reply
  through ``message.reply`` to the owner carries no mentions).  worker and reviewer are
  the two agents the ``targets`` example lists.  The refusals of an
  unknown agent and of another owner's agent carry the handler's messages.
  tests/daemon/contract_mock/group_story pins all of this against the
  published contract.
- Slices B1 & B3: ``group-page`` includes ``memberNames`` matching the
  story's members; ``conversations.create``'s ``release-group`` names the
  agent members with their ``a.<id>`` ids (matching what the GUI sends and
  ``selectorParams`` checks); ``conversations.members.remove`` adds
  ``remove-worker`` so removing either agent in the story group works.
- Product rename (2026-12-03): every derived id of the story was recorded
  again. ``GROUP_ID`` comes from the group mint tag, which names the product,
  so it moved with the rename; the owner ruled that the derivation seeds
  follow the rename as a breaking migration (R2). The three messages come
  from ``<product>:send:`` and ``<product>:reply:`` over the group id, so
  they moved twice over. The create, add and remove entry ids use a
  namespace that holds no product name, but their input is the group id, so
  they moved with it. The same standard-library formulas reproduce the
  previous literals from the source before the rename (merge parent
  ``0ca475467e``) and give these on the renamed source. The published
  contract carries the new values.
- Feed/recap slice 4a commit 1 (#746, 2026-12-13): ``group-page`` stays
  unchanged so ``test_group_story`` keeps its exact instant; a second
  ``conversations.history`` success case, ``group-page-with-recap``, sits
  after ``group-page`` and shows typed ``kind: "recap"`` blocks (published
  and draft) alongside ordinary group messages in the same release story.
"""

from __future__ import annotations

from typing import Any

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors

OPERATOR = "user:alice"
GROUP_ID = "g.5nwm5tv7i6fkxiryphjufinzvu"
WORKER_ID = "a.workeraaaaaaaaaaaaaaaaaaaa"
REVIEWER_ID = "a.revieweraaaaaaaaaaaaaaaaaa"
WORKER_ADDRESS = "agent:alice:node:a.workeraaaaaaaaaaaaaaaaaaaa"
REVIEWER_ADDRESS = "agent:alice:node:a.revieweraaaaaaaaaaaaaaaaaa"
CREATED_AT_MS = 1790000120000
TITLE = "release"
_ADD_ENTRY = "058578ff-4309-5f4e-9261-c5424bc445c9"
_REMOVE_ENTRY = "aba9be73-451f-5ce8-b9aa-b864e56c0b13"
_REMOVE_WORKER_ENTRY = "f3fbb8c8-631c-5b70-acdf-ef44c98a213b"
_ASKED = "9d8a1d0a-a425-54aa-aa4e-cf4181c07c44"
_POSTED = "177b169b-10bc-5b64-b466-385489614053"
_ANSWERED = "e92ae14b-dccb-57c9-ae32-6ec373320caa"
_ASKED_AT_MS = CREATED_AT_MS + 60000
_POSTED_AT_MS = CREATED_AT_MS + 120000
_ANSWERED_AT_MS = CREATED_AT_MS + 180000
_ADDED_AT_MS = CREATED_AT_MS + 300000
RECAP_PUBLISHED_ID = "5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e"
RECAP_DRAFT_ID = "7a3c5e1f-9b2d-5f4a-8c6e-2d4f6a8b0c1e"
RECAP_PUBLISHED_AT_MS = CREATED_AT_MS + 240000
RECAP_DRAFT_AT_MS = CREATED_AT_MS + 360000


def _member(member_id: str, name: str, at: int, *, address: str | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "memberId": member_id,
        "kind": "user" if address is None else "agent",
        "displayName": name,
        "manager": address is None,
        "canPublish": address is None,
        "joinedAtMs": at,
        "addedBy": OPERATOR,
    }
    if address is not None:
        record["address"] = address
    return record


_OWNER = _member(OPERATOR, "alice", CREATED_AT_MS)
_WORKER = _member(WORKER_ID, "worker", CREATED_AT_MS + 1, address=WORKER_ADDRESS)
_REVIEWER = _member(REVIEWER_ID, "reviewer", CREATED_AT_MS + 2, address=REVIEWER_ADDRESS)
_LATE_REVIEWER = _member(REVIEWER_ID, "reviewer", _ADDED_AT_MS, address=REVIEWER_ADDRESS)
_GROUP = {
    "ok": True,
    "conversationId": GROUP_ID,
    "groupId": GROUP_ID,
    "kind": "group",
    "title": TITLE,
    "createdBy": OPERATOR,
    "createdAtMs": CREATED_AT_MS,
    "members": [_OWNER, _WORKER, _REVIEWER],
}
GROUP_HEAD = {
    "kind": "group",
    "conversationId": GROUP_ID,
    "legacyConversationId": GROUP_ID,
    "groupId": GROUP_ID,
    "title": TITLE,
    "memberCount": 3,
    "lastMessageAtMs": _ANSWERED_AT_MS,
    "lastMessageId": _ANSWERED,
    "messages": 3,
    "messageClass": "interaction",
}
_UNKNOWN_GROUP = "g.unknowngroupaaaaaaaaaaaaaa"
_HTTP_ONLY_OWNER = (
    "over HTTP the caller is the owner; an empty answer is a successful call "
    "that changed nothing, shown as a success"
)


def _key(name: str) -> str:
    return f"example-{name}"


_POST_KEY = "example-post-release-tag-01"


def _post_params(**overrides: Any) -> dict[str, Any]:
    return {"from": OPERATOR, "conversationId": GROUP_ID, "message": "please tag the release",
            "summary": "please tag the release", "idempotencyKey": _POST_KEY,
            "replyTo": _ASKED, "mentions": [WORKER_ID], **overrides}


#: ``conversations.post`` (slice GH), the last set of ``GROUP_EXAMPLES``.
GROUP_POST_EXAMPLES = MethodExampleSet(
    method="conversations.post",
    cases=(
        MethodExample(
            name="owner-posts-reply", kind="success",
            description=(
                "alice answers her own request in the release group and mentions worker; "
                "one entry, one delivery whose target is the group"
            ),
            params=_post_params(),
            result={
                "ok": True, "actingPrincipal": OPERATOR, "operationId": _POST_KEY,
                "conversationId": GROUP_ID, "messageId": _POSTED,
                "deliveries": [{"target": GROUP_ID, "messageId": _POSTED,
                                "conversationId": GROUP_ID, "accepted": True,
                                "queued": False}],
            },
        ),
        MethodExample(
            name="withdrawn-feed-source", kind="domain-error",
            description="a feed continuation cannot add a group message after its source was withdrawn",
            params=_post_params(feedBlockId=_ASKED),
            error=MethodExampleError(
                ipc_errors.BLOCK_NOT_FOUND, "this group has no matching published recap",
                {"conversationId": GROUP_ID, "blockId": _ASKED},
            ),
        ),
        MethodExample(
            name="direct-conversation-id", kind="invalid-params",
            description="only a group id is posted to; a direct send is message.send",
            params=_post_params(conversationId="conversation-1"),
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT, "conversationId is malformed"
            ),
        ),
        MethodExample(
            name="unknown-group", kind="domain-error",
            description="no readable chat space holds this group",
            params=_post_params(conversationId=_UNKNOWN_GROUP),
            error=MethodExampleError(
                ipc_errors.CONVERSATION_NOT_FOUND, "no such group conversation",
                {"conversationId": _UNKNOWN_GROUP},
            ),
        ),
    ),
    empty_not_applicable="a post writes one entry or is refused",
)

_CHILD = {**_GROUP, "conversationId": "g." + "b" * 26,
          "title": "planning", "createdAtMs": CREATED_AT_MS + 5000}
_GROUP_CREATE = {"groupId": GROUP_ID, "title": "planning", "idempotencyKey": _key("planning")}


def _associated(method: str, params: dict[str, Any], result: dict[str, Any]) -> MethodExampleSet:
    return MethodExampleSet(
        method=method,
        cases=(
            MethodExample(name="planning", kind="success", description="Planning in the release group",
                          params=params, result=result),
            MethodExample(name="missing-group", kind="invalid-params", description="groupId is required",
                          params={k: v for k, v in params.items() if k != "groupId"},
                          error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "groupId is required")),
            MethodExample(name="unknown-group", kind="domain-error", description="No such group",
                          params={**params, "groupId": _UNKNOWN_GROUP},
                          error=MethodExampleError(ipc_errors.CONVERSATION_NOT_FOUND,
                                                   "no such group conversation",
                                                   {"conversationId": _UNKNOWN_GROUP})),
        ),
        empty_not_applicable="An existing group always has a root conversation.",
    )


_RECEPTION_TARGET = {"from": "user:guest", "recipient": WORKER_ADDRESS, "org": "support"}
_OFFER = {"document": "c." + "a" * 26, "replyId": "4" * 32}
_PRIVATE_CHAT = {"ok": True, "conversationId": "dc." + "b" * 26, "document": _OFFER["document"]}
_EXAMPLE_DEADLINE_MS = 4_102_444_800_000


GROUP_EXAMPLES = (
    MethodExampleSet(
        method="conversations.reception",
        cases=(
            MethodExample(
                name="prompt", kind="success", description="The question and reply were stored in this private chat",
                params={**_RECEPTION_TARGET, "action": "send", "text": "我想进群", "operation": "1" * 32},
                result={**_PRIVATE_CHAT, "phase": "prompt", "messageId": "1" * 32, "replyId": "2" * 32,
                        "expiresAt": _EXAMPLE_DEADLINE_MS},
            ),
            MethodExample(
                name="offer", kind="success", description="The original chat contains a group to confirm",
                params={**_RECEPTION_TARGET, "action": "send", "text": "请拉我进release", "operation": "3" * 32},
                result={**_PRIVATE_CHAT, **_OFFER, "phase": "offered", "messageId": "3" * 32,
                        "expiresAt": _EXAMPLE_DEADLINE_MS},
            ),
            MethodExample(
                name="display", kind="success", description="The session host retains the one-use receipt",
                params={**_RECEPTION_TARGET, **_OFFER, "action": "displayed"},
                result={"ok": True, "phase": "displayed", "receipt": "5" * 32},
            ),
            MethodExample(
                name="confirm", kind="success", description="The host attached the receipt to the confirmation",
                params={**_RECEPTION_TARGET, **_OFFER, "action": "send", "text": "确认",
                        "operation": "6" * 32, "receipt": "5" * 32},
                result={**_PRIVATE_CHAT, **_OFFER, "phase": "pending", "messageId": "6" * 32},
            ),
            MethodExample(
                name="status", kind="success", description="Only the result of this request was checked",
                params={**_RECEPTION_TARGET, **_OFFER, "action": "result"},
                result={"ok": True, "phase": "pending"},
            ),
            MethodExample(
                name="forget", kind="success", description="The original view closed before confirmation",
                params={**_RECEPTION_TARGET, **_OFFER, "action": "forget"},
                result={"ok": True, "phase": "forgotten"},
            ),
            MethodExample(
                name="none", kind="empty", description="No request in this chat",
                reason="No confirmation by this local account and device",
                params={**_RECEPTION_TARGET, "action": "result"},
                result={"ok": True, "phase": "none"},
            ),
            MethodExample(
                name="missing-org", kind="invalid-params", description="No explicit organization",
                params={"from": OPERATOR, "recipient": WORKER_ADDRESS, "action": "result"},
                error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "org is required"),
            ),
            MethodExample(
                name="other-operator", kind="domain-error", description="The caller cannot represent this account",
                params={"from": OPERATOR, "recipient": REVIEWER_ADDRESS, "org": "support", "action": "result"},
                error=MethodExampleError(ipc_errors.CALLER_NOT_AUTHORIZED, "requires the original local operator"),
            ),
        ),
    ),
    MethodExampleSet(
        method="conversations.admission",
        cases=(
            MethodExample(
                name="pending", kind="success", description="a verified application awaits manager review",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "action": "list"},
                result={"ok": True, "items": [{"request": "a" * 32, "applicant": "user:guest",
                    "title": "release", "recipient": "agent:alice:node:worker", "state": "pending", "expiresAt": 0}]},
            ),
            MethodExample(
                name="reception-off", kind="success", description="the creator has not assigned an Agent",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "action": "reception"},
                result={"ok": True, "items": [], "reception": {"org": None, "recipient": None, "version": "off"}},
            ),
            MethodExample(
                name="reception-on", kind="success", description="the creator checks the current Agent",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "action": "reception"},
                result={"ok": True, "items": [], "reception": {
                    "org": "group-12345678-1234-4234-8234-123456789abc",
                    "recipient": WORKER_ADDRESS, "version": "2b299596-53fb-48fe-ab05-03053ca4cdf4",
                }},
            ),
            MethodExample(
                name="empty", kind="empty", description="no applications", reason="no member has applied",
                params={"from": OPERATOR, "conversationId": _UNKNOWN_GROUP, "action": "list"},
                result={"ok": True, "items": []},
            ),
            MethodExample(
                name="missing-action", kind="invalid-params", description="missing action",
                params={"from": OPERATOR, "conversationId": GROUP_ID},
                error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "action is required"),
            ),
            MethodExample(
                name="wrong-manager", kind="domain-error", description="not the manager",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "action": "approve", "request": "b" * 32},
                error=MethodExampleError(ipc_errors.CALLER_NOT_AUTHORIZED, "only the manager can review"),
            ),
        ),
    ),
    _associated("conversations.group.create", _GROUP_CREATE, _CHILD),
    _associated("conversations.group.list", {"groupId": GROUP_ID}, {
        "ok": True, "groupId": GROUP_ID,
        "conversations": [{k: item[k] for k in ("groupId", "conversationId", "title", "createdBy", "createdAtMs")}
                          for item in (_GROUP, _CHILD)],
    }),
    MethodExampleSet(
        method="conversations.create",
        cases=(
            MethodExample(
                name="release-group", kind="success",
                description="alice creates the group release with worker and reviewer",
                params={"from": OPERATOR, "title": TITLE, "members": [WORKER_ID, REVIEWER_ID],
                        "idempotencyKey": _key("create")},
                result=_GROUP,
            ),
            MethodExample(
                name="missing-title", kind="invalid-params",
                description="a group needs a title",
                params={"from": OPERATOR, "members": ["worker"],
                        "idempotencyKey": _key("create")},
                error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "title is required"),
            ),
            MethodExample(
                name="unknown-agent", kind="domain-error",
                description="a member that names no agent of alice on this machine",
                params={"from": OPERATOR, "title": TITLE, "members": ["ghost"],
                        "idempotencyKey": _key("create-ghost")},
                error=MethodExampleError(
                    ipc_errors.AGENT_NOT_FOUND,
                    "no agent 'ghost' of this owner on this machine",
                    {"member": "ghost"},
                ),
            ),
            MethodExample(
                name="other-owner", kind="domain-error",
                description="an agent of another owner cannot join a group this round",
                params={"from": OPERATOR, "title": TITLE,
                        "members": ["agent:bob:node:a.bobagentaaaaaaaaaaaaaaaaaa"],
                        "idempotencyKey": _key("create-bob")},
                error=MethodExampleError(
                    ipc_errors.UNSUPPORTED_TARGET,
                    "a member of another owner cannot join this round",
                    {"member": "agent:bob:node:a.bobagentaaaaaaaaaaaaaaaaaa"},
                ),
            ),
        ),
        empty_not_applicable="a create always answers the group it made or replayed",
    ),
    MethodExampleSet(
        method="conversations.get",
        cases=(
            MethodExample(
                name="release-group", kind="success",
                description="the group as its owner sees it",
                params={"from": OPERATOR, "conversationId": GROUP_ID},
                result={**_GROUP, "self": OPERATOR, "canManageMembers": True},
            ),
            MethodExample(
                name="malformed-id", kind="invalid-params",
                description="the group id must match the declared pattern",
                params={"from": OPERATOR, "conversationId": "not-a-group"},
                error=MethodExampleError(
                    ipc_errors.INVALID_ARGUMENT, "conversationId is malformed"
                ),
            ),
            MethodExample(
                name="unknown-group", kind="domain-error",
                description="no readable chat space holds this group",
                params={"from": OPERATOR, "conversationId": _UNKNOWN_GROUP},
                error=MethodExampleError(
                    ipc_errors.CONVERSATION_NOT_FOUND, "no such group conversation",
                    {"conversationId": _UNKNOWN_GROUP},
                ),
            ),
        ),
        empty_not_applicable="a group always has its owner as a member",
    ),
    MethodExampleSet(
        method="conversations.members.add",
        cases=(
            MethodExample(
                name="add-reviewer", kind="success",
                description="alice adds reviewer back after removing it",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "member": "reviewer",
                        "idempotencyKey": _key("add")},
                result={"ok": True, "conversationId": GROUP_ID,
                        "members": [_OWNER, _WORKER, _LATE_REVIEWER], "entryId": _ADD_ENTRY},
            ),
            MethodExample(
                name="already-a-member", kind="success",
                description="adding a current member changes nothing",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "member": WORKER_ID,
                        "idempotencyKey": _key("add-again")},
                result={"ok": True, "conversationId": GROUP_ID,
                        "members": [_OWNER, _WORKER, _REVIEWER], "entryId": None},
            ),
            MethodExample(
                name="missing-member", kind="invalid-params",
                description="the member to add is required",
                params={"from": OPERATOR, "conversationId": GROUP_ID,
                        "idempotencyKey": _key("add")},
                error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "member is required"),
            ),
            MethodExample(
                name="unknown-agent", kind="domain-error",
                description="a member that names no agent of alice on this machine",
                params={"from": OPERATOR, "conversationId": GROUP_ID, "member": "ghost",
                        "idempotencyKey": _key("add-ghost")},
                error=MethodExampleError(
                    ipc_errors.AGENT_NOT_FOUND,
                    "no agent 'ghost' of this owner on this machine",
                    {"member": "ghost"},
                ),
            ),
        ),
        empty_not_applicable=_HTTP_ONLY_OWNER,
    ),
    MethodExampleSet(
        method="conversations.members.remove",
        cases=(
            MethodExample(
                name="remove-reviewer", kind="success",
                description="alice removes reviewer after worker's reply",
                params={"from": OPERATOR, "conversationId": GROUP_ID,
                        "memberId": REVIEWER_ID, "idempotencyKey": _key("remove")},
                result={"ok": True, "conversationId": GROUP_ID,
                        "members": [_OWNER, _WORKER], "entryId": _REMOVE_ENTRY},
            ),
            MethodExample(
                name="remove-worker", kind="success",
                description="alice removes worker from the release group",
                params={"from": OPERATOR, "conversationId": GROUP_ID,
                        "memberId": WORKER_ID, "idempotencyKey": _key("remove-worker")},
                result={"ok": True, "conversationId": GROUP_ID,
                        "members": [_OWNER, _REVIEWER], "entryId": _REMOVE_WORKER_ENTRY},
            ),
            MethodExample(
                name="not-a-member", kind="success",
                description="removing someone who is not a member changes nothing",
                params={"from": OPERATOR, "conversationId": GROUP_ID,
                        "memberId": REVIEWER_ID, "idempotencyKey": _key("remove-again")},
                result={"ok": True, "conversationId": GROUP_ID,
                        "members": [_OWNER, _WORKER], "entryId": None},
            ),
            MethodExample(
                name="missing-member-id", kind="invalid-params",
                description="the member id to remove is required",
                params={"from": OPERATOR, "conversationId": GROUP_ID,
                        "idempotencyKey": _key("remove")},
                error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "memberId is required"),
            ),
            MethodExample(
                name="owner-cannot-leave", kind="domain-error",
                description="the owner is a manager and cannot leave its own group",
                params={"from": OPERATOR, "conversationId": GROUP_ID,
                        "memberId": OPERATOR, "idempotencyKey": _key("leave")},
                error=MethodExampleError(
                    ipc_errors.INVALID_ARGUMENT, "the owner cannot leave a group"
                ),
            ),
        ),
        empty_not_applicable=_HTTP_ONLY_OWNER,
    ),
    GROUP_POST_EXAMPLES,
)

_CREATE_ENTRIES = (
    "167aa57a-a088-589d-9f8c-0bdd17980c55",
    "e69a67a1-4c5b-5882-9eb1-3f2cf52fda99",
    "aeb4877f-228d-5c54-a7d3-d9efdde85930",
)


def _system_entry(entry_id: str, at: int, event: str, member: str, sentence: str
                  ) -> dict[str, Any]:
    return {"kind": "message", "messageId": entry_id, "conversationId": GROUP_ID,
            "from": OPERATOR, "to": GROUP_ID, "intent": "request", "createdAtMs": at,
            "message": sentence, "origin": {}, "messageClass": "system",
            "system": {"event": event, "memberId": member}}


def _message_entry(entry_id: str, at: int, sender: str, text: str, **extra: Any
                   ) -> dict[str, Any]:
    return {"kind": "message", "messageId": entry_id, "conversationId": GROUP_ID,
            "from": sender, "to": GROUP_ID, "intent": "reply" if "replyTo" in extra else "request",
            "createdAtMs": at, "message": text, "origin": {}, "messageClass": "interaction",
            **extra}


def _recap_entry(entry_id: str, at: int, author: str, text: str, **extra: Any
                 ) -> dict[str, Any]:
    return _message_entry(entry_id, at, author, text, kind="recap", blockId=entry_id,
                          author=author, **extra)


_GROUP_BASE_ENTRIES = [
    _system_entry(_CREATE_ENTRIES[0], CREATED_AT_MS, "created", OPERATOR,
                  'alice created the group "release"'),
    _system_entry(_CREATE_ENTRIES[1], CREATED_AT_MS + 1, "member-added", WORKER_ID,
                  "alice added worker"),
    _system_entry(_CREATE_ENTRIES[2], CREATED_AT_MS + 2, "member-added",
                  REVIEWER_ID, "alice added reviewer"),
    _message_entry(_ASKED, _ASKED_AT_MS, OPERATOR, "please cut the release"),
    _message_entry(
        _POSTED, _POSTED_AT_MS, OPERATOR, "please tag the release",
        replyTo={"messageId": _ASKED, "from": OPERATOR,
                 "excerpt": "please cut the release"},
        mentions=[WORKER_ID],
    ),
    _message_entry(
        _ANSWERED, _ANSWERED_AT_MS, WORKER_ID, "tag is pushed",
        replyTo={"messageId": _POSTED, "from": OPERATOR,
                 "excerpt": "please tag the release"},
    ),
]


#: ``conversations.history`` cases for the group (slice GC3), in this world.
GROUP_HISTORY_CASES = (
    MethodExample(
        name="group-page", kind="success",
        description=(
            "the release group: its creation, two members joining, alice's request, "
            "her post that answers it and mentions worker, and worker's reply to the post"
        ),
        params={"from": OPERATOR, "conversationId": GROUP_ID},
        result={
            "ok": True,
            "conversationId": GROUP_ID,
            "entries": _GROUP_BASE_ENTRIES,
            "nextCursor": None,
            "legacyConversationId": GROUP_ID,
            "recordAvailable": True,
            "pageCompleteness": "complete",
            "memberNames": {
                OPERATOR: "alice",
                WORKER_ID: "worker",
                REVIEWER_ID: "reviewer",
            },
        },
    ),
    MethodExample(
        name="group-page-with-recap", kind="success",
        description=(
            "the release group with worker's published recap block and a newer draft recap block"
        ),
        params={"from": OPERATOR, "conversationId": GROUP_ID},
        result={
            "ok": True,
            "conversationId": GROUP_ID,
            "entries": [
                *_GROUP_BASE_ENTRIES,
                _recap_entry(
                    RECAP_PUBLISHED_ID,
                    RECAP_PUBLISHED_AT_MS,
                    WORKER_ID,
                    "worker cut the release branch and is tagging it at alice's request.",
                    tags=["release", "tagging"],
                    editedAtMs=RECAP_PUBLISHED_AT_MS + 2000,
                    published=True,
                    publishedBy=OPERATOR,
                    publishedAtMs=RECAP_PUBLISHED_AT_MS + 5000,
                ),
                _recap_entry(
                    RECAP_DRAFT_ID,
                    RECAP_DRAFT_AT_MS,
                    OPERATOR,
                    "reviewer was removed and added back to the release group.",
                    tags=[],
                    published=False,
                ),
            ],
            "nextCursor": None,
            "legacyConversationId": GROUP_ID,
            "recordAvailable": True,
            "pageCompleteness": "complete",
            "memberNames": {
                OPERATOR: "alice",
                WORKER_ID: "worker",
                REVIEWER_ID: "reviewer",
            },
        },
    ),
    MethodExample(
        name="unknown-group", kind="domain-error",
        description="no readable chat space holds this group",
        params={"from": OPERATOR, "conversationId": _UNKNOWN_GROUP},
        error=MethodExampleError(
            ipc_errors.CONVERSATION_NOT_FOUND, "no such group conversation",
            {"conversationId": _UNKNOWN_GROUP},
        ),
    ),
)

__all__ = [
    "CREATED_AT_MS",
    "GROUP_EXAMPLES",
    "GROUP_HISTORY_CASES",
    "GROUP_HEAD",
    "GROUP_POST_EXAMPLES",
    "GROUP_ID",
    "OPERATOR",
    "RECAP_DRAFT_AT_MS",
    "RECAP_DRAFT_ID",
    "RECAP_PUBLISHED_AT_MS",
    "RECAP_PUBLISHED_ID",
    "REVIEWER_ID",
    "WORKER_ID",
]
