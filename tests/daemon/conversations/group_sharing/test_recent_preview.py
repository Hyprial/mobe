"""Group recents use the reader's visible interactions independently of unread state."""

from tests.daemon.conversations.group_messages.group_message_support import OWNER, handle, make_group, send
from tests.daemon.conversations.group_requests.group_request_support import group_daemon
from tests.support.golden.app import golden_daemon as golden_daemon

UNREAD = "conversations.unread.list"
MARK = "conversations.read.mark"


def _preview(mid, author, text):
    return {"messageId": mid, "fromDisplayName": author, "excerpt": text, "bodyOmitted": False}


def test_latest_visible_post_is_independent_of_unread_count(golden_daemon, monkeypatch):
    boot = group_daemon(golden_daemon, monkeypatch)
    cid = make_group(boot, members=("alpha",))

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
    boot.call("conversations.members.add", conversationId=cid, member="beta", idempotencyKey="add")
    assert recent() == {"conversationId": cid, "unreadCount": 0, "lastReadMessageId": followup,
                        "preview": _preview(followup, "op", "updated")}
