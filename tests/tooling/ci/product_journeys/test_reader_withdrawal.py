"""F26.02 needs a fresh reader observation before a removal can prove permission loss."""
from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.kernel import RequestPortError


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "contract/e2e/product"))
    return importlib.import_module("shared_feed")


@pytest.mark.parametrize("fault", [
    None, "immediate", "stale-get", "stale-list", "stale-card", "no-state",
    "wrong-group", "wrong-block", "wrong-reason", "wrong-receipt", "lost-original", "broken-link", "partial-list",
])
def test_withdrawal_observed_before_removal(tmp_path, monkeypatch, feed, fault):
    now = [0]
    events = []
    post = {"conversationId": "g", "blockId": "m"}
    sender = {"conversationId": "g", "from": "user:a"}
    recipient = {"conversationId": "g", "from": "user:b"}
    chain = [("m", "original"), ("r", "reply"), ("q", "follow")]
    owner = SimpleNamespace()
    reader = SimpleNamespace(root=tmp_path)
    lab = SimpleNamespace(a=owner, b=reader)
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay))
    monkeypatch.setattr(feed, "time", clock)

    def request(method, params):
        if method == "feed.blocks.publish":
            events.append("publish")
            return {**post, "published": False, "blockId": "x" if fault == "wrong-receipt" else "m"}
        if method == "feed.blocks.list":
            events.append("list")
            return {"items": [post] if fault == "stale-list" else [], "nextCursor": "more" if fault == "partial-list" else None}
        assert method == "conversations.history"
        events.append("history")
        original = {"messageId": "m", "message": "original", "published": fault == "stale-card"}
        if fault == "no-state":
            original.pop("published")
        if fault == "lost-original":
            original["message"] = "replaced"
        return {"entries": [
            original, {"messageId": "r", "message": "reply", "replyTo": {"messageId": "m"}},
            {"messageId": "q", "message": "follow", "replyTo": {"messageId": "m" if fault == "broken-link" else "r"}},
        ]}

    def get(method, payload, **kwargs):
        assert method == "feed.blocks.get" and payload == {**post, "from": "user:b"}
        events.append("get")
        if fault == "stale-get" or (fault != "immediate" and now[0] < 2):
            return {"item": post}
        target = {**post}
        if fault == "wrong-group":
            target.update(conversationId="other")
        if fault == "wrong-block":
            target.update(blockId="another")
        code = "PERMISSION_DENIED" if fault == "wrong-reason" else "BLOCK_NOT_FOUND"
        raise RequestPortError(code, "controlled", target)

    def remove(*args, **kwargs):
        events.append("remove")
        return True

    reader.request = owner.request = request
    monkeypatch.setattr(feed, "daemon_request_once", get)
    monkeypatch.setattr(feed, "end_access", remove)
    monkeypatch.setattr(feed, "denied", lambda *a, **kw: True)
    monkeypatch.setattr(feed, "check_write", lambda *a, **kw: (True, []))
    verdict = feed.quote_access(lab, sender, recipient, chain, [])
    if fault is None or fault == "immediate":
        assert verdict["stage"] == "quote-removed" and verdict["denied"] and verdict["authorRetained"]
        assert events.count("remove") == 1
        assert events.index("get") < events.index("history") < events.index("remove")
        assert events.index("list") < events.index("remove")
        assert (now[0] == 0 if fault == "immediate" else now[0] >= 2)
        return
    assert "remove" not in events
    assert verdict["stage"] == (
        "withdrawn-quote-lost" if fault in {"broken-link", "lost-original", "wrong-receipt"}
        else "waiting-for-withdrawal"
    )
