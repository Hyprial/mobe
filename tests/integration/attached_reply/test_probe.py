import json, time
from mobe.kernel import connect_local_ipc, daemon_request_once
from tests.integration.request_http.conftest import DaemonProcess, isolation
__all__ = ["isolation"]

def test_probe(isolation):
    process = DaemonProcess(isolation); process.start()
    path = isolation.socket_path
    def ask(method, params): return daemon_request_once(method, params, socket_path=path, timeout=15)
    def show(tag):
        listed = ask("conversations.list", {"from": "user:h01-owner"})
        print(tag, "participant", listed["participant"])
        for row in listed["conversations"]:
            print("  HEAD", {k: row[k] for k in ("conversationId", "peer", "kind", "messages", "legacyConversationId")})
            for e in ask("conversations.history", {"from": "user:h01-owner", "conversationId": row["conversationId"], "mode": "tail"})["entries"]:
                print("    ", {k: e.get(k) for k in ("from", "to", "author", "message", "origin", "intent", "messageClass")})
    try:
        agent = ask("agent.attach", {"name": "ext"}); uri = agent.get("actor")
        sent = ask("message.send", {"from": "user:h01-owner", "to": [uri], "message": "hello", "summary": "hello", "idempotencyKey": "k" * 24})
        print("SENT", json.dumps(sent)[:400]); show("before")
        reply = ask("message.reply", {"from": "user:h01-owner", "onBehalfOf": "ext", "messageId": sent["messageId"], "message": "the answer", "summary": "the answer"})
        print("REPLY", json.dumps(reply)[:400]); show("after"); time.sleep(3); show("later")
        print("MSGSEND", json.dumps(ask("message.send", {"from": "user:h01-owner", "onBehalfOf": "ext", "to": ["user:h01-owner"], "message": "on my own", "summary": "own", "idempotencyKey": "m" * 24}))[:400]); time.sleep(2); show("sent on behalf")
    finally:
        process.stop()
