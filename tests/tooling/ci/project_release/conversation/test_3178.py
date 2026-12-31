"""Readbacks for the two-account conversation fixture."""

import importlib
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def suite(monkeypatch):
    product = Path(__file__).resolve().parents[5] / "contract/e2e/product"
    monkeypatch.syspath_prepend(str(product))
    return importlib.import_module("suite_3178")


def test_f28_03_reads_the_receivers_own_progress_only(suite, monkeypatch):
    reader = object()
    info = {"group": "g", "uidB": "u.b"}
    row = {"conversationId": "g", "lastReadMessageId": None, "unreadCount": 1,
           "preview": {"messageId": "original", "excerpt": "private"}}

    def request(peer, method, params):
        assert peer is reader and method == "conversations.unread.list"
        assert params == {"from": "user:u.b", "conversationIds": ["g"]}
        return {"items": [row]}

    monkeypatch.setattr(suite, "daemon_request", request)
    assert suite.read_progress(reader, info) == {"last": None, "unread": 1, "latest": "original"}
    row.update(lastReadMessageId="original", unreadCount=0, preview=None)
    assert suite.read_progress(reader, info) == {"last": "original", "unread": 0, "latest": None}
    row["conversationId"] = "other"
    with pytest.raises(AssertionError):
        suite.read_progress(reader, info)


def test_reverse_requires_more_than_the_message_id(suite):
    old, current = str(uuid4()), "1eb67b9c-d664-51f8-9f70-568b1c2a712c"
    user = {"role": "user", "content": "倒序 messageId " + old}
    tool = {"role": "tool", "content": "messageId " + current}
    with importlib.import_module("contract.e2e.product.provider").ConversationProvider() as model:
        model.request_bodies.extend([
            {"messages": [user, {"role": "user", "content": "read"}, tool]},
            {"messages": [user, {"role": "user", "content": "倒序"}, tool]},
        ])
        assert suite.turns(model, "group", "entry", "code") == [
            {"id": "entry", "reverse": False}, {"id": "entry", "reverse": True},
        ]
        assert not suite.turns(model, "other", "entry", "code")
        assert not suite.turns(model, "group", "other", "code")
        assert not suite.turns(model, "group", "entry", "other")


def test_readback_keeps_group_and_direct_messages_separate(suite, monkeypatch):
    completeness = {"pageCompleteness": "complete", "recordAvailable": True}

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
    assert suite.history(None, info) == {
        "directId": "dm", "groupId": "g", "direct": ["dm-send"], "group": ["g-send"],
    }
    for invalid in ({"recordAvailable": False}, {"nextOlderCursor": "more"}, {"conversationId": "other"}):
        completeness.update(invalid)
        with pytest.raises(AssertionError):
            suite.history(None, info)
        completeness.clear()
        completeness.update(pageCompleteness="complete", recordAvailable=True)
    completeness.clear()
    with pytest.raises(AssertionError):
        suite.history(None, info)


@pytest.mark.parametrize(("result", "expected"), [
    ("CONVERSATION_NOT_FOUND", True),
    ("CONVERSATION_NOT_MEMBER", True),
    ("timeout", False),
    ("listed", False),
    ("readable", False),
    ("other-error", False),
])
def test_namesake_cannot_read_the_selected_document(suite, monkeypatch, result, expected):
    from mobe.kernel import RequestPortError

    observer = object()

    def request(peer, method, params):
        assert peer is observer and params["from"] == "user:u.third"
        if method == "conversations.list":
            rows = [{"conversationId": "private"}] if result == "listed" else []
            return {"ok": True, "conversations": rows, "nextCursor": None}
        assert method == "conversations.history" and params["conversationId"] == "private"
        if result == "readable":
            return {"entries": []}
        if result == "timeout":
            raise RequestPortError("CONVERSATION_NOT_FOUND", "", response_missing=True)
        raise RequestPortError(result, "")

    monkeypatch.setattr(suite, "daemon_request", request)
    assert suite.denied_to_observer(observer, "u.third", "private") is expected


def test_offline_recheck_controls_only_the_isolated_receiver(suite, monkeypatch):
    events = []

    class Receiver:
        def stop(self):
            events.append("stop")

        def wait_stopped(self, timeout):
            events.append("stopped")

        def start(self):
            events.append("start")

    reader = Receiver()
    monkeypatch.setattr(suite, "serve_gui", lambda peer, stack: "ready" if peer is reader else None)
    control = suite.receiver_control(reader, None)
    with pytest.raises(ValueError):
        control("receiver-online")
    assert control("receiver-offline") is True
    assert events == ["stop", "stopped"]
    assert control("receiver-online") == "ready"
    assert events == ["stop", "stopped", "start"]
    with pytest.raises(ValueError):
        control("receiver-online")

    def unavailable():
        raise OSError

    monkeypatch.setattr(reader, "stop", unavailable)
    assert control("receiver-offline") is None


@pytest.mark.parametrize("failure", [AssertionError, TimeoutError, OSError])
def test_receiver_stop_wait_failure_is_not_missing_capability(suite, failure):
    events = []

    class Receiver:
        def stop(self):
            events.append("stop")

        def wait_stopped(self, timeout):
            events.append("wait")
            raise failure("still running")

        def start(self):
            pytest.fail("stop was not confirmed")

    control = suite.receiver_control(Receiver(), None)
    assert control("receiver-offline") == {"failed": True}
    assert events == ["stop", "wait"]


@pytest.mark.parametrize("stage", ["restart", "gui"])
def test_receiver_recovery_failure_is_not_missing_capability(suite, monkeypatch, stage):
    class Receiver:
        def stop(self):
            pass

        def wait_stopped(self, timeout):
            pass

        def start(self):
            if stage == "restart":
                raise AssertionError("restart failed")

    def failed_gui(peer, stack):
        raise AssertionError("gui failed")

    monkeypatch.setattr(suite, "serve_gui", failed_gui)
    control = suite.receiver_control(Receiver(), None)
    assert control("receiver-offline") is True
    assert control("receiver-online") == {"failed": True}


def test_receiver_without_restart_support_is_not_stopped(suite):
    class Unsupported:
        def stop(self):
            pytest.fail("no restart capability")

        def wait_stopped(self, timeout):
            pass

    assert suite.receiver_control(Unsupported(), None)("receiver-offline") is None
