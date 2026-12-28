"""Contract checks for the membership evidence used by the installed product tests."""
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


@pytest.mark.parametrize("method", ["conversations.history", "feed.blocks.get", "conversations.post"])
@pytest.mark.parametrize(("code", "data", "removed", "accepted"), [
    ("CONVERSATION_NOT_MEMBER", {"reason": "removed", "conversationId": "g1"}, True, True),
    ("CONVERSATION_NOT_MEMBER", {"reason": "removed", "conversationId": "other"}, True, False),
    ("CONVERSATION_NOT_MEMBER", {"conversationId": "g1"}, True, False),
    ("CONVERSATION_NOT_MEMBER", {"reason": "removed", "conversationId": "g1"}, False, False),
    ("CONVERSATION_NOT_FOUND", {"conversationId": "g1"}, False, True),
    ("CONVERSATION_NOT_FOUND", {"conversationId": "g2"}, False, False),
    ("CONVERSATION_NOT_FOUND", {}, False, False),
    ("CONVERSATION_NOT_FOUND", None, False, False),
    ("CONVERSATION_NOT_FOUND", {"conversationId": "g1", "reason": "removed"}, False, False),
    ("CONVERSATION_NOT_FOUND", {"conversationId": "g1"}, True, False),
    ("CONVERSATION_NOT_FOUND", {}, True, False),
    ("CONVERSATION_NOT_FOUND", {"reason": "removed"}, False, False),
    ("CONVERSATION_NOT_MEMBER", {"reason": "left", "conversationId": "g1"}, True, False),
    ("PERMISSION_DENIED", {}, False, False),
    ("BLOCK_NOT_FOUND", {}, False, False),
    (None, None, True, False),
    (None, None, False, False),
])
def test_denial_requires_the_exact_operation_and_target(feed, tmp_path, monkeypatch, method, code, data, removed, accepted):
    params = {"from": "user:member", "conversationId": "g1"}

    def respond(actual, payload, *, socket_path, timeout):
        assert (actual, payload) == (method, params)
        assert socket_path == tmp_path / "state/daemon.sock"
        if code:
            raise RequestPortError(code, "denied", data)
        return {"entries": []}

    monkeypatch.setattr(feed, "daemon_request_once", respond, raising=False)
    assert feed.denied(SimpleNamespace(root=tmp_path), method, params, removed=removed) is accepted


def test_unavailable_is_not_evidence_of_denial(feed, monkeypatch, tmp_path):
    def unavailable(*args, **kwargs):
        raise RequestPortError("DAEMON_UNAVAILABLE", "unavailable")

    monkeypatch.setattr(feed, "daemon_request_once", unavailable, raising=False)
    with pytest.raises(RequestPortError):
        feed.denied(SimpleNamespace(root=tmp_path), "conversations.history", {"conversationId": "g1"}, removed=True)


@pytest.mark.parametrize(("change", "expected"), [
    ({}, True), ({"phase": "left"}, False), ({"available": True}, False), ({"joinId": "new"}, False),
    ({"account": "user:other"}, False), ({"organization": "wrong"}, False), ({"conversationId": "other"}, False),
])
def test_end_is_bound_to_the_original_join(feed, change, expected):
    params = {"conversationId": "g1", "from": "user:member"}
    item = {"conversationId": "g1", "account": "user:member", "organization": feed.ORG, "joinId": "old",
            "available": False, "phase": "removed"} | change
    assert feed.matches_admission([item], params, "old", "removed") is expected
    assert not feed.matches_admission([item, item], params, "old", "removed")
    assert not feed.matches_admission([], params, "old", "removed")


@pytest.mark.parametrize(("leave", "defect"), [
    (False, None), (True, None),
    (False, "wrong_tombstone"), (True, "wrong_tombstone"), (True, "older_join"),
    (False, "false_ok"), (False, "wrong_target"), (False, "no_entry"), (False, "blank_entry"),
    (False, "bad_receipt_roster"), (False, "duplicate_on_receipt"),
    (False, "wrong_readback"), (False, "still_joined"), (True, "still_joined"),
    (False, "extra_removed"), (True, "extra_removed"), (False, "history_accessible"),
])
def test_access_needs_receipt_readback_and_matching_end(feed, monkeypatch, leave, defect):
    sender = {"from": "user:owner", "conversationId": "g1"}
    recipient = {"from": "user:member", "conversationId": "g1"}
    membership = {"conversationId": "g1", "account": recipient["from"], "organization": feed.ORG,
                  "joinId": "original", "available": True, "phase": "member", "version": "v1"}
    remaining = [{"memberId": sender["from"]}, {"memberId": "agent:other"}]
    original = [*remaining, {"memberId": recipient["from"]}]
    complete = False
    step = iter([0, 0, 90])

    def request(method, params):
        nonlocal complete
        if method == "conversations.get":
            assert params == sender
            roster = remaining if complete else original
            if defect == "still_joined":
                roster = original
            if complete and defect == "extra_removed":
                roster = remaining[:1]
            cid = "g2" if complete and defect == "wrong_readback" else "g1"
            return {"ok": True, "conversationId": cid, "createdBy": sender["from"], "members": roster}
        if method == "conversations.members.leave.status":
            assert params == recipient
            if not complete:
                return {"items": [membership]}
            phase = "left" if leave != (defect == "wrong_tombstone") else "removed"
            return {"items": [dict(membership, phase=phase, available=False)]}
        assert not complete
        complete = True
        if leave:
            assert method == "conversations.members.leave"
            assert params == dict(recipient, joinId="original", version="v1")
            join = "earlier" if defect == "older_join" else "original"
            return {"item": dict(membership, phase="waiting", available=False, joinId=join)}
        assert method == "conversations.members.remove"
        assert params["memberId"] == recipient["from"] and params["idempotencyKey"]
        assert {k: params[k] for k in sender} == sender
        return {"ok": defect != "false_ok", "conversationId": "g2" if defect == "wrong_target" else "g1",
                "entryId": {"no_entry": None, "blank_entry": ""}.get(defect, "event"),
                "members": {"bad_receipt_roster": original, "duplicate_on_receipt": remaining * 2}.get(
                    defect, remaining[::-1])}

    def history(daemon, method, params, *, removed):
        assert method == "conversations.history" and removed is not leave
        assert all(params[key] == value for key, value in recipient.items())
        return defect != "history_accessible"

    devices = SimpleNamespace(a=SimpleNamespace(request=request), b=SimpleNamespace(request=request))
    monkeypatch.setattr(feed, "time", SimpleNamespace(monotonic=lambda: next(step), sleep=lambda delay: None))
    monkeypatch.setattr(feed, "denied", history)
    assert feed.end_access(devices, sender, recipient, leave=leave) is (defect is None)


@pytest.mark.parametrize(("rejected", "landed"), [(True, False), (True, True), (False, False), (False, True)])
@pytest.mark.parametrize("removed", [False, True])
def test_refusal_does_not_replace_the_root_readback(feed, monkeypatch, rejected, landed, removed):
    sent = []
    sender = {"from": "user:owner", "conversationId": "g1"}
    recipient = {"from": "user:member", "conversationId": "g1"}
    reader = object()

    def post(daemon, method, params, **kwargs):
        assert daemon is reader and method == "conversations.post"
        assert all(params[k] == v for k, v in recipient.items())
        assert params["replyTo"] == params["feedBlockId"] == "post-id"
        assert kwargs == {"removed": removed}
        sent.append(params["message"])
        return rejected

    def read(method, params):
        assert method == "conversations.history" and sent
        assert all(params[k] == v for k, v in sender.items())
        return {"entries": [{"message": sent[0]}] if landed else []}

    monkeypatch.setattr(feed, "denied", post)
    verdict, entries = feed.check_write(SimpleNamespace(request=read), reader, sender, recipient, "post-id",
                                       removed=removed)
    assert verdict is (rejected and not landed)
    assert len(entries) == int(landed)
    assert len(sent) == 1
