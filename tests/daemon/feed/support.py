"""Isolated harness over real LocalOrgFs for slice 4c feed service tests."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from mobe.core.app.composition.cells import CellSpaces
from mobe.core.domain.messaging.interface import update_blocks
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.kernel import DaemonRequestError, ipc_errors

OWNER_ID, OWNER_NAME = "user:alice", "alice"
WORKER_ID = "a.workeraaaaaaaaaaaaaaaaaaaa"
REVIEWER_ID = "a.revieweraaaaaaaaaaaaaaaaaa"
OTHER_USER_ID = "user:bob"

GROUP_ID = "g.5nwm5tv7i6fkxiryphjufinzvu"
DIRECT_ID = "c.conversationoneaaaaaaaaaaa"
HIDDEN_GROUP_ID = "g.hiddenfeedaaaaaaaaaaaaaaaa"
MISSING_GROUP_ID = "g.unknowngroupaaaaaaaaaaaaaa"

ORG_DEV, ORG_EMPTY, ORG_UNJOINED = "group-mobe-dev", "group-mobe-context", "group-other"

RECAP_PUB_ID = "5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e"
RECAP_DRAFT_ID = "7a3c5e1f-9b2d-5f4a-8c6e-2d4f6a8b0c1e"
DIRECT_RECAP_ID = "recap-direct-design-01"
HIDDEN_RECAP_ID = "recap-hidden-01"
ASKED_MSG_ID = "9d8a1d0a-a425-54aa-aa4e-cf4181c07c44"
REPLY_1_ID = "2b4d6f8a-0c1e-5a3b-9d7f-4e6a8c0b2d1f"
REPLY_2_ID = "3c5e7a9b-1d2f-5c4a-8e6b-5f7a9c1b3e2d"
MENTION_MSG_ID = "8c0e2a4b-6d1f-5b3c-8e5a-7f9b1d3c5e0a"
SELF_REPLY_ID = "4d6f8a0c-2e3a-5d5b-9f7c-6a8b0d2c4f3e"
BASE_MS = 1790000120000


def seed_blocks(fs: LocalOrgFs, space: str, conversation_id: str, mapping: dict[str, str]) -> None:
    update_blocks(fs, space, conversation_id, lambda values: values.update(mapping))


def _member(member_id: str, kind: str, name: str, *, manager: bool, joined_at: int, added_by: str) -> dict[str, Any]:
    return {
        "memberId": member_id, "kind": kind, "displayName": name,
        "manager": manager, "canPublish": manager, "joinedAtMs": joined_at, "addedBy": added_by,
    }


def _msg(mid: str, cid: str, sender: str, to: str, at_ms: int, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "kind": "message", "messageId": mid, "blockId": mid, "author": sender,
        "conversationId": cid, "from": sender, "to": to, "intent": "request",
        "createdAtMs": at_ms, "message": text, "origin": {}, "messageClass": "interaction",
        **extra,
    }


def _recap(
    mid: str, cid: str, sender: str, to: str, at_ms: int, text: str, tags: list[str],
    *, published: bool, by: str | None = None, pub_at: int | None = None, edited_at: int | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": "recap", "messageId": mid, "blockId": mid, "author": sender,
        "conversationId": cid, "from": sender, "to": to, "intent": "request",
        "createdAtMs": at_ms, "message": text, "tags": tags, "published": published, "origin": {},
    }
    if edited_at is not None:
        row["editedAtMs"] = edited_at
    if published and by is not None and pub_at is not None:
        row["publishedBy"] = by
        row["publishedAtMs"] = pub_at
    return row


@dataclass
class ConversationFixture:
    conversation_id: str
    kind: str
    title: str | None
    org: str | None
    members: list[dict[str, Any]]
    member_names: dict[str, str]
    entries: list[dict[str, Any]]
    created_by: str = OWNER_ID
    peer: str | None = None


@dataclass
class FakeFeedApp:
    owner: str = OWNER_NAME
    node_id: str = "node-1"
    agents: Any = None
    conversations: dict[str, ConversationFixture] = field(default_factory=dict)
    joined_orgs: set[str] = field(default_factory=lambda: {ORG_DEV, ORG_EMPTY})
    history_calls: int = 0
    _feed_service: Any = None
    _conversation_blocks_port: Any = None
    _personal_state_port: Any = None

    def trusted_owner_uid(self) -> str:
        return self.owner

    def _history_caller(self, method: str, params: dict[str, Any], trusted_origin: str | None) -> Any:
        subject = params.get("onBehalfOf") or params.get("actor") or params.get("from")
        if not isinstance(subject, str) or not subject:
            code = ipc_errors.SENDER_NOT_AUTHENTICATED if trusted_origin == "ipc" else ipc_errors.INVALID_ARGUMENT
            raise DaemonRequestError(code, f"{method} requires caller identity")
        return SimpleNamespace(subject=subject, sender=subject, via="operator")

    def _feed_org_joined(self, org: str) -> bool:
        return org in self.joined_orgs

    def _feed_conversation_org(self, conversation_id: str) -> str | None:
        conv = self.conversations.get(conversation_id)
        return None if conv is None else conv.org

    def _ipc_feed_request(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None,
    ) -> dict[str, Any]:
        from mobe.core.app.application.messaging.feed import feed_dispatch

        return feed_dispatch(method, self, params, trusted_message_origin=_trusted_message_origin)

    def _is_member(self, conv: ConversationFixture, subject: str) -> bool:
        return any(m["memberId"] == subject for m in conv.members)

    def _ipc_conversations_list(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None,
    ) -> dict[str, Any]:
        caller = self._history_caller(method, params, _trusted_message_origin)
        kinds = set(params.get("kinds") or ["direct"])
        heads = []
        for conv in self.conversations.values():
            if not self._is_member(conv, caller.subject):
                continue
            last_at = max((e["createdAtMs"] for e in conv.entries), default=BASE_MS)
            last_id = conv.entries[-1]["messageId"] if conv.entries else "m-0"
            if conv.kind == "group" and "group" in kinds:
                heads.append({
                    "kind": "group", "conversationId": conv.conversation_id,
                    "legacyConversationId": conv.conversation_id, "title": conv.title or "",
                    "memberCount": len(conv.members), "lastMessageAtMs": last_at,
                    "lastMessageId": last_id, "messages": len(conv.entries), "messageClass": "interaction",
                })
            elif conv.kind == "direct" and "direct" in kinds:
                heads.append({
                    "conversationId": conv.conversation_id, "kind": "agent",
                    "peer": conv.peer or WORKER_ID, "legacyConversationId": "conversation-1",
                    "lastMessageAtMs": last_at, "lastMessageId": last_id,
                    "messages": max(1, len(conv.entries)), "messageClass": "interaction",
                })
        return {"ok": True, "participant": caller.subject, "conversations": heads, "nextCursor": None, "recordAvailable": True}

    def _feed_get_group(
        self, conversation_id: str, params: dict[str, Any], trusted_origin: str | None,
    ) -> dict[str, Any]:
        caller = self._history_caller("conversations.get", params, trusted_origin)
        conv = self.conversations.get(conversation_id)
        if conv is None or conv.kind != "group":
            raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_FOUND, "no such group", {"conversationId": conversation_id})
        member = next((m for m in conv.members if m["memberId"] == caller.subject), None)
        if member is None:
            raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_MEMBER, "not a member", {"conversationId": conversation_id})
        return {
            "ok": True, "conversationId": conv.conversation_id, "kind": "group",
            "title": conv.title or "", "createdBy": conv.created_by, "createdAtMs": BASE_MS,
            "members": list(conv.members), "self": member["memberId"], "canManageMembers": bool(member["manager"]),
        }

    def _ipc_conversations_history(
        self, method: str, params: dict[str, Any], _trusted_message_origin: str | None = None,
    ) -> dict[str, Any]:
        self.history_calls += 1
        caller = self._history_caller(method, params, _trusted_message_origin)
        cid = str(params["conversationId"])
        conv = self.conversations.get(cid)
        empty = {"ok": True, "conversationId": cid, "entries": [], "nextCursor": None, "legacyConversationId": None, "recordAvailable": True, "pageCompleteness": "complete"}
        if conv is None:
            if cid.startswith("g."):
                raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_FOUND, "no such group", {"conversationId": cid})
            return empty
        if not self._is_member(conv, caller.subject):
            if cid.startswith("g."):
                raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_MEMBER, "not a member", {"conversationId": cid})
            return empty
        result: dict[str, Any] = {
            **empty,
            "entries": [dict(entry) for entry in conv.entries],
            "legacyConversationId": cid if conv.kind == "group" else "conversation-1",
        }
        if conv.kind == "group":
            result["memberNames"] = dict(conv.member_names)
        return result


def build_demo_app() -> tuple[FakeFeedApp, LocalOrgFs, str]:
    fs = LocalOrgFs(author=OWNER_ID)
    home = CellSpaces(fs).private_space(OWNER_ID)
    assert home is not None
    space = home.space_id
    owner_m = _member(OWNER_ID, "user", "alice", manager=True, joined_at=BASE_MS, added_by=OWNER_ID)
    worker_m = _member(WORKER_ID, "agent", "worker", manager=False, joined_at=BASE_MS + 1, added_by=OWNER_ID)
    reviewer_m = _member(REVIEWER_ID, "agent", "reviewer", manager=False, joined_at=BASE_MS + 2, added_by=OWNER_ID)
    bob_m = _member(OTHER_USER_ID, "user", "bob", manager=True, joined_at=BASE_MS, added_by=OTHER_USER_ID)
    pub_at, direct_pub_at = BASE_MS + 245000, BASE_MS + 840000

    group_entries = [
        _msg(ASKED_MSG_ID, GROUP_ID, OWNER_ID, GROUP_ID, BASE_MS + 60000, "please cut the release"),
        _recap(
            RECAP_PUB_ID, GROUP_ID, WORKER_ID, GROUP_ID, BASE_MS + 240000,
            "worker cut the release branch and is tagging it at alice's request.",
            ["release", "tagging"], published=True, by=OWNER_ID, pub_at=pub_at, edited_at=BASE_MS + 242000,
        ),
        _msg(
            REPLY_1_ID, GROUP_ID, WORKER_ID, GROUP_ID, pub_at + 60000, "the v1.4.0 tag is pushed",
            intent="reply", replyTo={"messageId": RECAP_PUB_ID, "from": WORKER_ID, "excerpt": "worker cut the release branch"},
            mentions=[OWNER_ID],
        ),
        _msg(
            SELF_REPLY_ID, GROUP_ID, OWNER_ID, GROUP_ID, pub_at + 70000, "thanks, checking checksums",
            intent="reply", replyTo={"messageId": REPLY_1_ID, "from": WORKER_ID, "excerpt": "the v1.4.0 tag is pushed"},
        ),
        _msg(
            REPLY_2_ID, GROUP_ID, REVIEWER_ID, GROUP_ID, pub_at + 90000, "checksums verified",
            intent="reply", replyTo={"messageId": SELF_REPLY_ID, "from": OWNER_ID, "excerpt": "thanks, checking checksums"},
        ),
        _msg(
            MENTION_MSG_ID, GROUP_ID, WORKER_ID, GROUP_ID, pub_at + 30000, "@alice the notes are drafted",
            intent="reply", replyTo={"messageId": RECAP_PUB_ID, "from": WORKER_ID, "excerpt": "worker cut the release branch"},
            mentions=[OWNER_ID],
        ),
        _recap(RECAP_DRAFT_ID, GROUP_ID, OWNER_ID, GROUP_ID, BASE_MS + 360000, "draft recap not published", ["draft"], published=False),
    ]
    direct_entries = [
        _recap(
            DIRECT_RECAP_ID, "conversation-1", WORKER_ID, OWNER_ID, direct_pub_at - 10000,
            "worker drafted the settings page layout.", ["design"], published=True, by=OWNER_ID, pub_at=direct_pub_at,
        ),
    ]
    hidden_entries = [
        _recap(
            HIDDEN_RECAP_ID, HIDDEN_GROUP_ID, OTHER_USER_ID, HIDDEN_GROUP_ID, BASE_MS + 500000,
            "secret bob recap", ["secret"], published=True, by=OTHER_USER_ID, pub_at=BASE_MS + 505000,
        ),
    ]
    for cid, rows in ((GROUP_ID, group_entries), (DIRECT_ID, direct_entries), (HIDDEN_GROUP_ID, hidden_entries)):
        seed_blocks(fs, space, cid, {e["messageId"]: json.dumps(e, sort_keys=True) for e in rows})

    app = FakeFeedApp(conversations={
        GROUP_ID: ConversationFixture(
            GROUP_ID, "group", "release", ORG_DEV, [owner_m, worker_m, reviewer_m],
            {OWNER_ID: "alice", WORKER_ID: "worker", REVIEWER_ID: "reviewer"}, group_entries,
        ),
        DIRECT_ID: ConversationFixture(
            DIRECT_ID, "direct", None, None, [owner_m, worker_m],
            {OWNER_ID: "alice", WORKER_ID: "worker"}, direct_entries, peer=WORKER_ID,
        ),
        HIDDEN_GROUP_ID: ConversationFixture(
            HIDDEN_GROUP_ID, "group", "bob-only", ORG_DEV, [bob_m],
            {OTHER_USER_ID: "bob"}, hidden_entries, created_by=OTHER_USER_ID,
        ),
    })
    return app, fs, space
