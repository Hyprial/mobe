"""The consumer's pending list over stored bodies, through the real custody inbox."""

from __future__ import annotations

import pytest

from tests.support.golden.app import golden_daemon as golden_daemon

BODIES = {
    "plain": "常规正文 ✅",
    "high": "before \ud83d after",
    "low": "before \udc00 after",
}


@pytest.mark.parametrize("body", sorted(BODIES))
def test_pending_list_reads_every_stored_body(body, golden_daemon, monkeypatch) -> None:
    """The pending list answers with every stored message, whatever one stored body holds."""

    from tests.daemon.conversations.group_requests.group_request_support import group_daemon

    booted = group_daemon(golden_daemon, monkeypatch)
    agent = booted.address("alpha")
    for key, text in (("first", "plain note"), ("second", BODIES[body]), ("third", "last note")):
        sent = booted.app.handle("message.send", {
            "from": "user:op", "to": [agent], "message": text, "summary": f"summary {key}",
            "idempotencyKey": key,
        }, _trusted_message_origin="ipc")
        assert sent["ok"]
    booted.advance()
    assert len(booted.app._inbox.pending_messages(agent)) == 3

    listed = booted.app.handle("message.pending.list", booted.caller("alpha"), _trusted_message_origin="ipc")

    assert [row["summary"] for row in listed["messages"]] == ["summary first", "summary second", "summary third"]
    assert all(row["bodyBytes"] > 0 for row in listed["messages"])
