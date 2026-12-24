"""One idempotencyKey names one content (#2762).

A repeated key with the same content answers the first result and sends
nothing.  A repeated key with other content is refused with INVALID_ARGUMENT
and stores nothing, for an agent, for this node's own user and for a group.
Every test posts through ``message.send`` on the golden daemon and reads the
real custody inbox (or the real group document).

Receipts of an older build are reproduced by editing the rows such a build
would have left: a digest taken without the summary, a random conversation,
no sender copy, a reply body without ``replyTo``, a released body.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.domain.messaging.delivery.bodies import residue_payload, text_sha256
from mobe.core.domain.messaging.inbox.actor.custody.submit import DeliveryCustodySubmitMixin
from mobe.core.domain.messaging.inbox.envelope import stored_message
from mobe.core.edge.api.mcp import StatelessDaemonProxy
from mobe.core.edge.api.mcp.api import DaemonDisconnected
from mobe.kernel import DaemonRequestError
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.channels.mcp.contracts.test_mcp_daemon_alignment import (
    DaemonWireBridgeConnection,
    DaemonWireBridgeFactory,
)
from tests.daemon.conversations.bypass.bypass_support import QUEUE_TABLES, Booted, queue_rows
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    group_daemon,
    make_group,
    messages,
    refused as group_refused,
    send as group_send,
)
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_bound_owner,
)
from tests.support.golden.app import (
    ALPHA,
    BETA,
    GAMMA,
    SESSIONS,
    build_golden_daemon,
    close_golden_daemon,
    golden_daemon as golden_daemon,
    release_determinism,
)

KEY = "one-key"
OTHER_CONTENT = {
    "text": {"message": "second text"},
    "summary": {"summary": "second summary"},
    "topic": {"topic": "second topic"},
    "conversation": {"conversationId": "conv-second"},
    "kind": {"kind": "recap", "tags": ["release"]},
}


def _post(app: Any, to: tuple[str, ...] = (BETA,), **content: Any) -> dict[str, Any]:
    return app.handle("message.send", {
        **session(ALPHA), "to": list(to), "summary": "first summary", "message": "first text",
        "topic": "first topic", "conversationId": "conv-first", "idempotencyKey": KEY, **content,
    })


def _rows(app: Any) -> dict[str, dict[str, dict[str, Any]]]:
    return {table: queue_rows(app, table) for table in QUEUE_TABLES}


def _refuse(app: Any, to: tuple[str, ...] = (BETA,), **content: Any) -> DaemonRequestError:
    """The refusal of one send that must leave every queue table as it was."""

    before = _rows(app)
    with pytest.raises(DaemonRequestError) as raised:
        _post(app, to, **content)
    assert raised.value.code == "INVALID_ARGUMENT"
    assert "the new content was not sent" in str(raised.value)
    assert _rows(app) == before
    return raised.value


def _edit(app: Any, statement: str, values: tuple[Any, ...]) -> None:
    with closing(sqlite3.connect(app.state_dir / "inbox.sqlite3", timeout=10)) as db, db:
        assert db.execute(statement, values).rowcount == 1


def _copy_row(app: Any, message_id: str) -> Any:
    with closing(sqlite3.connect(app.state_dir / "inbox.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        return db.execute("SELECT * FROM sender_copies WHERE message_id = ?", (message_id,)).fetchone()


def _digest_without_summary(app: Any, message_id: str) -> None:
    stored = stored_message(_copy_row(app, message_id))
    _edit(app, "UPDATE actor_submission_receipts SET command_digest = ? WHERE message_id = ?", (
        DeliveryCustodySubmitMixin._submission_command_digest(replace(stored, summary=None)),
        message_id,
    ))


@pytest.fixture
def booted(golden_daemon, monkeypatch) -> Booted:
    return boot_with_bound_owner(golden_daemon, monkeypatch)


@pytest.mark.parametrize("target", [BETA, BOUND_TARGET])
def test_the_same_content_answers_the_first_result(booted: Booted, target: str) -> None:
    first = _post(booted.app, (target,))
    before = _rows(booted.app)

    again = _post(booted.app, (target,))

    assert first["ok"] and again["ok"]
    assert again["messageId"] == first["messageId"]
    assert again["conversationId"] == first["conversationId"]
    assert again["deliveries"][0]["accepted"] is True
    assert _rows(booted.app) == before


@pytest.mark.parametrize("target", [BETA, BOUND_TARGET])
@pytest.mark.parametrize("field", sorted(OTHER_CONTENT))
def test_other_content_under_the_key_is_refused(booted: Booted, target: str, field: str) -> None:
    first = _post(booted.app, (target,))

    error = _refuse(booted.app, (target,), **OTHER_CONTENT[field])

    assert error.data == {"target": target, "messageId": first["messageId"]}
    assert _post(booted.app, (target,))["messageId"] == first["messageId"]


def test_another_reply_target_is_refused(booted: Booted) -> None:
    app = booted.app
    asked = [
        app.handle("message.send", {
            **session(BETA), "to": [ALPHA], "summary": f"question {index}", "message": f"question {index}",
            "conversationId": "conv-first", "idempotencyKey": f"question-{index}",
        })["messageId"]
        for index in range(2)
    ]
    first = _post(app, replyTo=asked[0])

    assert _post(app, replyTo=asked[0])["messageId"] == first["messageId"]
    _refuse(app, replyTo=asked[1])
    _refuse(app)


def test_a_repeat_from_another_entry_point_is_not_a_conflict(booted: Booted) -> None:
    """The stored origin is the daemon's record, not content of the caller."""

    app = booted.app
    first = _post(app)
    row = _copy_row(app, first["messageId"])
    body = json.loads(row["payload"])
    body["origin"] = {"via": "elsewhere", "createdAtMs": 1}
    payload = json.dumps(body, separators=(",", ":")).encode()
    _edit(app, "UPDATE sender_copies SET payload = ?, created_at_ms = 1 WHERE message_id = ?",
          (payload, first["messageId"]))
    stored = replace(stored_message(row), payload=payload, summary="first summary")
    _edit(app, "UPDATE actor_submission_receipts SET command_digest = ? WHERE message_id = ?",
          (DeliveryCustodySubmitMixin._submission_command_digest(stored), first["messageId"]))

    assert _post(app)["messageId"] == first["messageId"]
    _refuse(app, summary="second summary")


def test_a_fan_out_repeats_one_target_and_sends_the_other(booted: Booted) -> None:
    app = booted.app
    first = _post(app)

    both = _post(app, (BETA, GAMMA))

    to_beta, to_gamma = both["deliveries"]
    assert to_beta["messageId"] == first["messageId"]
    assert to_gamma["accepted"] and to_gamma["messageId"] != first["messageId"]
    copies = queue_rows(app, "sender_copies")
    assert copies[to_gamma["messageId"]]["recipient"] == GAMMA


def test_a_fan_out_with_one_conflict_reaches_no_target(booted: Booted) -> None:
    app = booted.app
    first = app.handle("message.send", {
        **session(ALPHA), "to": [GAMMA, BETA], "summary": "first summary", "message": "first text",
        "topic": "first topic", "conversationId": "conv-first", "idempotencyKey": KEY,
    })

    error = _refuse(app, (BOUND_TARGET, BETA), message="second text")

    assert error.data == {"target": BETA, "messageId": first["deliveries"][1]["messageId"]}


def test_a_refused_send_does_not_open_its_conversation(booted: Booted, monkeypatch) -> None:
    app = booted.app
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(app, "_is_dispatch_candidate", lambda **_: True)
    monkeypatch.setattr(app, "_classify_dispatch_send", lambda message, *, conversation_is_new: seen.append(
        (message.conversation_id, conversation_is_new)))
    _post(app)
    _refuse(app, conversationId="conv-second")

    _post(app, conversationId="conv-second", idempotencyKey="another-key")

    assert seen == [("conv-first", True), ("conv-second", True)]


def test_a_receipt_without_a_summary_digest_is_still_a_repeat(booted: Booted) -> None:
    app = booted.app
    first = _post(app)
    _digest_without_summary(app, first["messageId"])

    assert _post(app)["messageId"] == first["messageId"]
    assert _post(app, summary="second summary")["messageId"] == first["messageId"]
    _refuse(app, message="second text")


def test_an_older_random_conversation_is_still_a_repeat(booted: Booted) -> None:
    app = booted.app
    content = {**session(ALPHA), "to": [BETA], "summary": "first summary", "message": "first text",
               "idempotencyKey": KEY}
    first = app.handle("message.send", dict(content))
    _edit(app, "UPDATE sender_copies SET conversation_id = 'old-random' WHERE message_id = ?",
          (first["messageId"],))
    _digest_without_summary(app, first["messageId"])

    assert app.handle("message.send", dict(content))["messageId"] == first["messageId"]


def test_an_older_reply_without_its_target_is_still_a_repeat(booted: Booted) -> None:
    app = booted.app
    asked = app.handle("message.send", {
        **session(BETA), "to": [ALPHA], "summary": "question", "message": "question",
        "conversationId": "conv-first", "idempotencyKey": "question",
    })["messageId"]
    first = _post(app, replyTo=asked)
    body = json.loads(_copy_row(app, first["messageId"])["payload"])
    del body["replyTo"]
    _edit(app, "UPDATE sender_copies SET payload = ? WHERE message_id = ?",
          (json.dumps(body, separators=(",", ":")).encode(), first["messageId"]))
    _digest_without_summary(app, first["messageId"])

    assert _post(app, replyTo=asked)["messageId"] == first["messageId"]


def test_a_receipt_without_a_sender_copy_keeps_the_first_answer(booted: Booted) -> None:
    app = booted.app
    first = _post(app)
    _edit(app, "DELETE FROM sender_copies WHERE message_id = ?", (first["messageId"],))

    assert _post(app, message="second text")["messageId"] == first["messageId"]


def test_a_released_body_is_compared_by_its_text_digest(booted: Booted) -> None:
    app = booted.app
    first = _post(app)
    payload = _copy_row(app, first["messageId"])["payload"]
    _edit(app, "UPDATE sender_copies SET payload = ?, body_dropped_at_ms = 1, body_text_sha256 = ?"
          " WHERE message_id = ?", (residue_payload(payload), text_sha256(payload), first["messageId"]))

    assert _post(app)["messageId"] == first["messageId"]
    _refuse(app, message="second text")


@pytest.mark.parametrize("reader", ["send_conflicts", "submission_result_for_message"])
def test_a_failing_read_does_not_block_a_send(booted: Booted, monkeypatch, reader: str) -> None:
    app = booted.app
    first = _post(app)
    calls: list[str] = []

    def broken(message_id: str, **_content: Any) -> Any:
        calls.append(message_id)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(app._inbox, reader, broken)

    assert _post(app)["messageId"] == first["messageId"]
    assert calls == [first["messageId"]]
    assert _post(app, idempotencyKey="fresh-key")["deliveries"][0]["accepted"] is True


def test_a_repeat_after_a_daemon_restart(tmp_path, monkeypatch) -> None:
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    daemon = build_golden_daemon(before, monkeypatch)
    try:
        first = _post(daemon.app)
        database = daemon.app.state_dir / "inbox.sqlite3"
    finally:
        close_golden_daemon(daemon.app)
        release_determinism()
    state = after / "home" / "state"
    state.mkdir(parents=True)
    shutil.copy2(database, state / "inbox.sqlite3")

    daemon = build_golden_daemon(after, monkeypatch)
    try:
        rows = _rows(daemon.app)
        assert first["messageId"] in rows["sender_copies"]
        assert _post(daemon.app)["messageId"] == first["messageId"]
        assert _rows(daemon.app) == rows
        _refuse(daemon.app, message="second text")
        _refuse(daemon.app, summary="second summary")
    finally:
        close_golden_daemon(daemon.app)
        release_determinism()


def test_the_mcp_resend_after_a_lost_answer_is_a_repeat(booted: Booted, monkeypatch) -> None:
    app = booted.app
    calls: list[tuple[str, str]] = []
    dispatch = DaemonWireBridgeConnection.request

    async def lose_the_first_answer(connection, method, params, *, request_id):
        reply = await dispatch(connection, method, params, request_id=request_id)
        calls.append((request_id, reply["messageId"]))
        if len(calls) == 1:
            raise DaemonDisconnected("answer lost after the message was stored")
        return reply

    monkeypatch.setattr(DaemonWireBridgeConnection, "request", lose_the_first_answer)
    before = set(queue_rows(app, "sender_copies"))

    answer = asyncio.run(StatelessDaemonProxy(DaemonWireBridgeFactory(app)).call(
        actor=ALPHA, session_ref=SESSIONS["alpha"], method="message.send", mutation=True,
        params={"to": [BETA], "summary": "first summary", "message": "first text"},
    ))

    assert len(calls) == 2 and calls[0] == calls[1]
    assert set(queue_rows(app, "sender_copies")) - before == {answer["messageId"]}


def test_a_group_key_names_one_content(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    mention = [booted.agent_id("alpha")]
    root = group_send(booted, group, "root", key="root")["messageId"]
    content = {"conversationId": group, "message": "first text", "summary": "first summary",
               "replyTo": root, "mentions": mention, "idempotencyKey": KEY}
    first = booted.app.handle("message.send", {**booted.caller(OWNER), **content},
                              _trusted_message_origin="ipc")
    written = [entry["messageId"] for entry in messages(booted, group)]

    again = booted.app.handle("message.send", {**booted.caller(OWNER), **content},
                              _trusted_message_origin="ipc")
    assert again["deliveries"] == [{**first["deliveries"][0], "duplicate": True}]
    for change in (
        {"message": "second text"}, {"summary": "second summary"}, {"replyTo": None},
        {"mentions": []}, {"kind": "recap", "tags": ["release"]},
    ):
        error = group_refused(booted, "message.send", **{**content, **change})
        assert error.code == "INVALID_ARGUMENT", change
        assert "the new content was not sent" in str(error), change
    assert [entry["messageId"] for entry in messages(booted, group)] == written
