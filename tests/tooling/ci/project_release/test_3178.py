"""Readbacks for the two-account conversation fixture."""

import importlib
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def suite(monkeypatch):
    product = Path(__file__).resolve().parents[4] / "contract/e2e/product"
    monkeypatch.syspath_prepend(str(product))
    return importlib.import_module("suite_3178")


def test_reverse_requires_more_than_the_message_id(suite):
    old, current = str(uuid4()), str(uuid4())
    user = {"role": "user", "content": "倒序 messageId " + old}
    tool = {"role": "tool", "content": "messageId " + current}
    with importlib.import_module("contract.e2e.product.provider").ConversationProvider() as model:
        model.request_bodies.extend([
            {"messages": [user, {"role": "user", "content": "read"}, tool]},
            {"messages": [user, {"role": "user", "content": "倒序"}, tool]},
        ])
        assert suite.turns(model) == [{"id": current, "reverse": False}, {"id": current, "reverse": True}]


def test_readback_keeps_group_and_direct_messages_separate(suite, monkeypatch):
    completeness = {"pageCompleteness": "complete"}

    def request(peer, method, params):
        if method == "conversations.list":
            return {"ok": True, "nextCursor": None, "conversations": [
                {"peer": "user:other", "conversationId": "wrong"},
                {"peer": "user:b", "conversationId": "dm"},
            ]}
        assert method == "conversations.history"
        key = params["conversationId"]
        return {"ok": True, "conversationId": key, "nextCursor": None, **completeness,
                "entries": [{"messageId": key + "-send"}, {"messageId": "leave", "messageClass": "system"}]}

    monkeypatch.setattr(suite, "daemon_request", request)
    info = {"uidA": "a", "uidB": "b", "group": "g"}
    assert suite.history(None, info) == {"directId": "dm", "direct": ["dm-send"], "group": ["g-send"]}
    completeness.clear()
    with pytest.raises(AssertionError):
        suite.history(None, info)
