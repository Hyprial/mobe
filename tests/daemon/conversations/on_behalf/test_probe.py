import json
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET as TARGET, boot_with_bound_owner
from tests.daemon.conversations.bypass.bypass_support import settle
from tests.support.golden.app import ALPHA, golden_daemon as golden_daemon
from mobe.core.app.application.messaging.inbox_surface.history.records import record_heads_for
from mobe.core.app.application.messaging.inbox_surface.history import _thread_key, conversation_authority

def test_probe(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch); app = booted.app
    def ask(method, params): return app.handle(method, {"from": TARGET, **params}, _trusted_message_origin="ipc")
    def show(tag):
        print("\n==", tag)
        for row in ask("conversations.list", {})["conversations"]:
            print("  HEAD", {k: row[k] for k in ("conversationId", "peer", "kind", "messages")})
            for e in ask("conversations.history", {"conversationId": row["conversationId"], "mode": "tail"})["entries"]:
                print("    ", {k: e.get(k) for k in ("from", "to", "author", "message", "origin", "intent", "messageClass")})
        heads, ok = record_heads_for(app, keys=app._consumer_read_keys(TARGET), thread_key=_thread_key(app), authority=conversation_authority(app))
        for h in heads: print("  RECORD HEAD", h.conversation_id, h.peer, h.kind, h.messages, ok)
    sent = ask("message.send", {"to": [ALPHA], "message": "hello", "summary": "hello", "idempotencyKey": "k" * 24})
    settle(booted); show("before")
    print("REPLY", json.dumps(ask("message.reply", {"onBehalfOf": ALPHA, "messageId": sent["messageId"], "message": "the answer", "summary": "a"}))[:300])
    show("queue only"); settle(booted); show("recorded")
    own = ask("message.send", {"onBehalfOf": ALPHA, "to": [TARGET], "message": "on my own", "summary": "own", "idempotencyKey": "m" * 24})
    print("SEND", json.dumps(own)[:300]); settle(booted); show("send on behalf")
