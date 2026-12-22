"""Isolated harness over real LocalOrgFs for slice 4c feed service tests."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import json
from types import SimpleNamespace

from mobe.core.app.application.messaging.feed import _FeedMixin
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.domain.messaging.interface import BlockPublish, publish_key, update_blocks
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


def _conversation(members, entries):
    return SimpleNamespace(
        entries=entries,
        members=[{"memberId": mid, "kind": "user" if mid.startswith("user:") else "agent",
                  "manager": mid == members[0], "canPublish": mid == members[0]} for mid in members],
    )


class FakeFeedApp(_FeedMixin):
    owner = OWNER_NAME
    agents = None
    history_calls = 0

    def trusted_owner_uid(self):
        return self.owner

    def _history_caller(self, method, params, trusted_origin):
        subject = params.get("from")
        if not subject:
            raise DaemonRequestError(ipc_errors.SENDER_NOT_AUTHENTICATED, "caller required")
        return SimpleNamespace(subject=subject, sender=subject, via="operator")

    def _authenticated_message_caller(self, params, *, method, trusted_origin):
        return self._history_caller(method, params, trusted_origin)

    def _visible(self, cid, caller):
        conv = self.conversations.get(cid)
        if conv is None:
            raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_FOUND, "no conversation")
        if not any(m["memberId"] == caller for m in conv.members):
            raise DaemonRequestError(ipc_errors.CONVERSATION_NOT_MEMBER, "not a member")
        return conv

    def _ipc_conversations_list(self, method, params, _trusted_message_origin=None):
        heads = [{"conversationId": cid, "messages": len(c.entries)}
                 for cid, c in self.conversations.items()
                 if any(m["memberId"] == params["from"] for m in c.members)]
        return {"conversations": heads, "recordAvailable": True}

    def _feed_get_group(self, cid, params, trusted_origin):
        conv = self._visible(cid, params["from"])
        return {"title": "release", "members": conv.members, "canManageMembers": params["from"] == OWNER_ID}

    def _ipc_conversations_history(self, method, params, _trusted_message_origin=None):
        self.history_calls += 1
        conv = self._visible(params["conversationId"], params["from"])
        return {"entries": [dict(e) for e in conv.entries], "recordAvailable": True}


def build_demo_app():
    app = FakeFeedApp()
    fs = LocalOrgFs(author=OWNER_ID, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    app._conversation_placement = OwnerHomePlacement(app, fs=fs)
    space = app._conversation_placement.write_space(OWNER_ID)
    fs.create_space(ORG_EMPTY)
    org = fs.create_space(ORG_DEV).space_id
    update_blocks(fs, org, GROUP_ID, lambda rows: rows.update(marker="1"))

    def row(mid, sender, offset, *, kind="message", to=GROUP_ID, reply=None, **extra):
        data = {
            "kind": kind, "blockId": mid, "messageId": mid, "author": sender,
            "from": sender, "to": to, "message": mid, "createdAtMs": BASE_MS + offset, **extra,
        }
        if reply:
            data["replyTo"] = {"messageId": reply, "from": WORKER_ID}
        return data

    def recap(mid, sender, offset, to, tag, published=True):
        return row(mid, sender, offset, kind="recap", to=to, tags=[tag], published=published,
                   publishedBy=OWNER_ID, publishedAtMs=BASE_MS + offset, editedAtMs=BASE_MS + offset + 1)

    app.conversations = {
        GROUP_ID: _conversation([OWNER_ID, WORKER_ID, REVIEWER_ID], [
            row(ASKED_MSG_ID, OWNER_ID, 1),
            recap(RECAP_PUB_ID, WORKER_ID, 2, GROUP_ID, "release"),
            row(REPLY_1_ID, WORKER_ID, 4, reply=RECAP_PUB_ID, mentions=[OWNER_ID]),
            row(SELF_REPLY_ID, OWNER_ID, 5, reply=REPLY_1_ID),
            row(REPLY_2_ID, REVIEWER_ID, 6, reply=SELF_REPLY_ID),
            row(MENTION_MSG_ID, WORKER_ID, 3, reply=RECAP_PUB_ID, mentions=[OWNER_ID]),
            recap(RECAP_DRAFT_ID, OWNER_ID, 7, GROUP_ID, "draft", False),
        ]),
        DIRECT_ID: _conversation([OWNER_ID, WORKER_ID], [
            recap(DIRECT_RECAP_ID, WORKER_ID, 8, OWNER_ID, "design"),
        ]),
        HIDDEN_GROUP_ID: _conversation([OTHER_USER_ID], [
            recap(HIDDEN_RECAP_ID, OTHER_USER_ID, 9, HIDDEN_GROUP_ID, "secret"),
        ]),
    }
    for cid, conv in app.conversations.items():
        values = {e["messageId"]: json.dumps(e) for e in conv.entries}
        for e in conv.entries:
            if e.get("published"):
                bid, at = e["blockId"], e["publishedAtMs"]
                values[publish_key(bid)] = BlockPublish(bid, True, OWNER_ID, at, at).to_wire()
        update_blocks(fs, space, cid, lambda rows, items=values: rows.update(items))
    return app, fs, space


def call(app, op: str, who: str = OWNER_ID, **params):
    return app._ipc_feed_request(f"feed.blocks.{op}", {"from": who, **params})
