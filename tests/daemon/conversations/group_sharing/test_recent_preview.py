"""Group recents use the reader's visible interactions independently of unread state."""

from types import SimpleNamespace

from mobe.core.app.application.messaging.inbox_surface.groups import group_read_state
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from tests.daemon.conversations.group_messages.group_message_support import OWNER, handle, send
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.support.golden.app import golden_daemon as golden_daemon

UNREAD = "conversations.unread.list"
MARK = "conversations.read.mark"


def _preview(mid, author, text):
    return {"messageId": mid, "fromDisplayName": author, "excerpt": text, "bodyOmitted": False}


def test_latest_visible_post_is_independent_of_unread_count(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)

    def recent():
        [item] = handle(boot, UNREAD, conversationIds=[cid])["items"]
        return item

    assert recent()["preview"] is None
    question = send(boot, cid, "question", key="question", mentions=[boot.agent_id("alpha")])["messageId"]
    assert recent() == {"conversationId": cid, "unreadCount": 0, "lastReadMessageId": None,
                        "preview": _preview(question, "op", "question")}
    answer = send(boot, cid, "answer", "alpha", key="answer", replyTo=question)["messageId"]
    assert recent()["unreadCount"] == 1
    assert recent()["preview"] == _preview(answer, "alpha", "answer")
    followup = send(boot, cid, "follow-up", key="followup", replyTo=answer)["messageId"]
    assert recent() == {"conversationId": cid, "unreadCount": 1, "lastReadMessageId": None,
                        "preview": _preview(followup, "op", "follow-up")}
    handle(boot, MARK, conversationId=cid, throughMessageId=followup)
    handle(boot, "conversations.block.edit", OWNER, conversationId=cid, blockId=followup, message="updated")
    boot.call(ADD, conversationId=cid, member="beta", idempotencyKey="add")
    assert recent() == {"conversationId": cid, "unreadCount": 0, "lastReadMessageId": followup,
                        "preview": _preview(followup, "op", "updated")}


def test_remote_preview_respects_projection_and_survives_mark_read(golden_daemon, monkeypatch):
    boot, cid = _setup(golden_daemon, monkeypatch)
    first, second, _, _ = _pair(boot, monkeypatch)
    guest = second.app
    guest._conversation_placement = OwnerHomePlacement(guest, fs=LocalOrgFs(author="user:guest"))
    guest._direct_messages = SimpleNamespace(groups=second)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")

    def items():
        return group_read_state(guest, UNREAD, {"conversationIds": [cid]}, "ipc")["items"]

    try:
        private = send(boot, cid, "before admission", key="private")["messageId"]
        boot.advance()
        boot.call(ADD, conversationId=cid, member="org/support/user:guest", idempotencyKey="add")
        first.sync()
        assert items() == [{"conversationId": cid, "unreadCount": 0, "lastReadMessageId": None, "preview": None}]
        answer = send(boot, cid, "visible reply", "alpha", key="reply", replyTo=private)["messageId"]
        first.sync()
        preview = _preview(answer, "alpha", "visible reply")
        assert items() == [{"conversationId": cid, "unreadCount": 1, "lastReadMessageId": None, "preview": preview}]
        group_read_state(guest, MARK, {"conversationId": cid, "throughMessageId": answer}, "ipc")
        assert items() == [{"conversationId": cid, "unreadCount": 0, "lastReadMessageId": answer, "preview": preview}]
        latest = send(boot, cid, "new", key="latest")["messageId"]
        first.sync()
        assert items() == [{"conversationId": cid, "unreadCount": 1, "lastReadMessageId": answer,
                            "preview": _preview(latest, "op", "new")}]
        boot.call("conversations.members.remove", conversationId=cid, memberId="user:guest", idempotencyKey="remove")
        first.sync()
        assert items() == []
    finally:
        first.close()
        second.close()
