"""Offline counterexamples for the group product adapter's negative assertions."""

import importlib.util
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[4] / "contract/e2e"


@pytest.fixture
def adapter(monkeypatch):
    monkeypatch.syspath_prepend(str(E2E))
    spec = importlib.util.spec_from_file_location("product_groups", E2E / "product/group_members.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def group(adapter):
    return adapter.Group((("owner", "member"), ("bob", "alice"), "org", "agent"), "group-id")


@pytest.mark.parametrize(("available", "listed", "hidden"), [
    (True, True, False),
    (False, False, False),
    (True, False, True),
])
def test_history_denial_alone_does_not_hide_a_group(adapter, group, monkeypatch, available, listed, hidden):
    pages = []

    def request(node, method, params):
        assert node == "member" and params["from"] == "user:alice"
        if method == "conversations.history":
            raise adapter.RequestPortError(adapter.ipc_errors.CONVERSATION_NOT_MEMBER, "removed")
        assert method == "conversations.list"
        cursor = params.get("cursor")
        pages.append(cursor)
        if params.get("kinds") != ["group"]:
            return {"recordAvailable": True, "conversations": [], "nextCursor": None}
        if cursor is None:
            return {"recordAvailable": True, "conversations": [{"conversationId": "other"}], "nextCursor": "next"}
        rows = [{"conversationId": group.key}] if listed else []
        return {"recordAvailable": available, "conversations": rows, "nextCursor": None}

    monkeypatch.setattr(adapter, "daemon_request", request)
    assert group.hidden() is hidden
    assert pages == [None, "next"]


def test_negative_history_waits_for_complete_available_page(group, monkeypatch):
    pages = iter([
        (True, "syncing", []),
        (False, "complete", []),
        (True, "complete", [{"message": "late"}]),
    ])

    def request(*args, **params):
        available, status, entries = next(pages)
        return {"recordAvailable": available, "pageCompleteness": status, "entries": entries, "nextCursor": None}

    monkeypatch.setattr(group, "request", request)
    assert group.history(0) == ["late"]


@pytest.mark.parametrize("unexpected", ["旧窗口草稿", "重连后旧群探针"])
def test_accepted_old_window_post_fails_owner_readback(adapter, group, monkeypatch, unexpected):
    monkeypatch.setattr(group, "roster", lambda who: group.expected(False))
    monkeypatch.setattr(group, "history", lambda who: ["取消后可发言", unexpected])
    monkeypatch.setattr(group, "request", lambda *args, **kwargs: {})
    monkeypatch.setattr(group, "hidden", lambda: True)
    monkeypatch.setattr(group, "refuse_post", lambda: None)
    results = {"G25": {"outcome": "BLOCKED"}}
    adapter.readback(group, {"writes": ["add", "remove"], "checks": {}, "removalKey": "key"}, results)
    assert results["G25"]["outcome"] == "FAIL"
