"""One idempotencyKey names one content (#2762).

A repeated key with the same content answers the first result and sends
nothing.  A repeated key with other content is refused with INVALID_ARGUMENT
and stores nothing, for an agent, for this node's own user and for a group.
Every test posts through ``message.send`` on the golden daemon and reads the
real custody inbox (or the real group document).

Receipts of an older build are reproduced by editing the rows such a build
would have left: a digest taken without the summary, no sender copy, a reply
body without ``replyTo``, a released body.

``OLD_RECEIPTS`` are fixed literals, so a change of today's payload, id or
digest code cannot move them along.  The message id and the payload are copied
from the recorded golden snapshots
(``agent-roundtrip.json`` step 1 for the send, ``interaction-after-drop.json``
for the payload form of an agent send without topic).  The digests are SHA-256
over the command as compact JSON with sorted keys, computed by a separate
script that imports no product code and reproduces the pinned digest of
``tests/daemon/inbox/summary/test_summary_digest.py``.  The second sample was
stored from an older address of the sender, in the default conversation of
that address, before summaries were digested.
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
from mobe.kernel import DaemonRequestError, ipc_errors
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
    ADAPTER,
    ALPHA,
    BETA,
    GAMMA,
    SESSIONS,
    build_golden_daemon,
    close_golden_daemon,
    golden_daemon as golden_daemon,
    release_determinism,
)
from tests.support.identity.cell_push import edit_gateway, install_cell, push_cell

KEY = "one-key"
OLD_MESSAGE_ID = "899f56f1-d74a-5e5a-bf3d-c9f5f1346519"
OLD_PAYLOAD = b'{"message":"body request","topic":null,"origin":{"via":"session"}}'
OLD_RECEIPTS = {
    "named": (
        "agent:op:node-1:alpha", "conv-request",
        "sha256:43c40fb9f65d98124af35cab80031a77bfeae312255dcf812db364167074e61a",
    ),
    "default-of-an-older-address": (
        "agent:op:older-node:alpha", "dc.hsbfkjb7oxmuaivn4q24heg7ee",
        "sha256:3e3b97e9804c2f300a5cc313e116eacdbe552453bf3ce6d1c6208208e30da009",
    ),
}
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


@pytest.mark.parametrize("sample", sorted(OLD_RECEIPTS))
def test_a_fixed_old_receipt_is_still_a_repeat(booted: Booted, sample: str) -> None:
    app = booted.app
    sender, conversation, digest = OLD_RECEIPTS[sample]
    _edit(app, """INSERT INTO sender_copies (message_id, conversation_id, sender, recipient, payload,
                    intent, lifecycle, idempotency_key, created_at_ms)
                  VALUES (?, ?, ?, 'agent:op:node-1:beta', ?, 'request', 'durable_service',
                          'key-request:agent:op:node-1:beta:0', 1700000000000)""",
          (OLD_MESSAGE_ID, conversation, sender, OLD_PAYLOAD))
    _edit(app, """INSERT INTO actor_submission_receipts
                    (correlation_id, command_digest, message_id, accepted, queued, recorded_at_ms)
                  VALUES ('old-correlation', ?, ?, 1, 0, 1700000000000)""", (digest, OLD_MESSAGE_ID))
    content = {**session(ALPHA), "to": [BETA], "summary": "summary request", "message": "body request",
               "idempotencyKey": "key-request"}
    if sample == "named":
        content["conversationId"] = conversation
    before = _rows(app)

    again = app.handle("message.send", dict(content))

    assert again["messageId"] == OLD_MESSAGE_ID
    assert again["conversationId"] == again["deliveries"][0]["conversationId"] == conversation
    assert _rows(app) == before
    changes = [{"message": "other text"}] + ([{"summary": "other summary"}] if sample == "named" else [])
    for change in changes:
        with pytest.raises(DaemonRequestError) as raised:
            app.handle("message.send", {**content, **change})
        assert raised.value.code == "INVALID_ARGUMENT", change
    assert _rows(app) == before


@pytest.mark.parametrize("target", [BETA, BOUND_TARGET])
def test_leaving_out_the_named_conversation_is_other_content(booted: Booted, target: str) -> None:
    first = _post(booted.app, (target,))
    assert first["conversationId"] == "conv-first"

    _refuse(booted.app, (target,), conversationId=None)


@pytest.mark.parametrize("target", [BETA, BOUND_TARGET])
def test_naming_the_default_conversation_is_the_same_content(booted: Booted, target: str) -> None:
    first = _post(booted.app, (target,), conversationId=None)

    again = _post(booted.app, (target,), conversationId=first["conversationId"])

    assert again["messageId"] == first["messageId"]
    assert again["conversationId"] == first["conversationId"]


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


def _break_receipt_read(app: Any, patch: Any, *only: str) -> list[str]:
    """Fail the receipt read, for the named message ids or for every one."""

    read = app._inbox.submission_result_for_message
    failed: list[str] = []

    def broken(message_id: str) -> Any:
        if only and message_id not in only:
            return read(message_id)
        failed.append(message_id)
        raise sqlite3.OperationalError("disk I/O error")

    patch.setattr(app._inbox, "submission_result_for_message", broken)
    return failed


@pytest.mark.parametrize("change", [{}, {"message": "second text"}])
def test_a_keyed_send_with_a_failing_receipt_read_reaches_no_target(booted: Booted, monkeypatch, change) -> None:
    """GAMMA is new and comes first, and only the read for the second target fails."""

    app = booted.app
    first = _post(app, (BETA, BOUND_TARGET))
    repeated = first["deliveries"][1]["messageId"]
    before = _rows(app)

    with monkeypatch.context() as fault:
        failed = _break_receipt_read(app, fault, repeated)
        with pytest.raises(ipc_errors.DaemonUnavailableError) as raised:
            _post(app, (GAMMA, BOUND_TARGET), **change)

    assert failed == [repeated]
    assert "unknown whether this content was sent before" in str(raised.value)
    assert _rows(app) == before


def test_the_repeat_after_a_failing_receipt_read_sends_once(booted: Booted, monkeypatch) -> None:
    app = booted.app
    before = set(queue_rows(app, "sender_copies"))
    with monkeypatch.context() as fault:
        _break_receipt_read(app, fault)
        with pytest.raises(ipc_errors.DaemonUnavailableError):
            _post(app)
    assert set(queue_rows(app, "sender_copies")) == before

    sent = _post(app)

    assert sent["deliveries"][0]["accepted"] is True
    assert _post(app)["messageId"] == sent["messageId"]
    assert set(queue_rows(app, "sender_copies")) - before == {sent["messageId"]}


@pytest.mark.parametrize("entry", ["handler", "ipc"])
def test_a_send_without_a_key_goes_out_despite_a_failing_receipt_read(booted: Booted, monkeypatch, entry) -> None:
    """Over IPC the daemon fills the key in from the request id; that is not the caller's key."""

    app = booted.app
    params = {**session(ALPHA), "to": [BETA], "summary": "first summary", "message": "first text"}
    failed = _break_receipt_read(app, monkeypatch)

    if entry == "handler":
        sent = app.handle("message.send", params)
    else:
        frame = {"version": 1, "id": "request-without-a-key", "method": "message.send", "params": params}
        sent = app._response(json.dumps(frame).encode())["result"]

    assert failed == [sent["messageId"]]
    assert sent["deliveries"][0]["accepted"] is True
    assert sent["messageId"] in queue_rows(app, "sender_copies")


def _custody(app: Any, message_id: str) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of one send, with the arrival id that a second delivery would change."""

    columns = {"inbox": "arrival_id, consumed, created_at_ms, payload", "outbox": "rowid",
               "sender_copies": "rowid, created_at_ms, payload", "dlq": "rowid"}
    with closing(sqlite3.connect(app.state_dir / "inbox.sqlite3")) as db:
        return {
            table: db.execute(f"SELECT {names} FROM {table} WHERE message_id = ?", (message_id,)).fetchall()
            for table, names in columns.items()
        }


def _receipts(app: Any, message_id: str) -> int:
    with closing(sqlite3.connect(app.state_dir / "inbox.sqlite3")) as db:
        return db.execute("SELECT COUNT(*) FROM actor_submission_receipts WHERE message_id = ?",
                          (message_id,)).fetchone()[0]


@pytest.mark.parametrize(("target", "acknowledged"), [(BETA, False), (BETA, True), (BOUND_TARGET, False)])
def test_a_resent_request_without_a_key_arrives_once_when_its_receipt_is_unreadable(
    booted: Booted, monkeypatch, target: str, acknowledged: bool,
) -> None:
    """The answer is lost and the same request comes again; the receipt read then fails once.

    The second submit does run, which its own receipt row proves.  The inbox
    below drops it by message id and idempotency key, and the copy to the
    user's chat is reserved by message id.
    """

    app, posts = booted.app, booted.daemon.gateway.calls
    if target == BOUND_TARGET:
        alpha = app.agents.require("alpha")
        edit_gateway(app, defaultRoute="dm")
        install_cell(app, push_cell(alpha, {alpha.uri: ("harness", None), "im": ("adapter", ADAPTER)}))
    already_posted = len(posts)
    known = {table: set(rows) for table, rows in _rows(app).items()}
    frame = json.dumps({"version": 1, "id": "request-sent-twice", "method": "message.send", "params": {
        **session(ALPHA), "to": [target], "summary": "first summary", "message": "first text",
    }}).encode()

    message_id = app._response(frame)["result"]["messageId"]
    if acknowledged:
        app.handle("message.read_body", {**session(BETA), "messageId": message_id})
        app.handle("message.ack", {**session(BETA), "messageId": message_id})
    delivered = _custody(app, message_id)
    assert [len(delivered[table]) for table in ("inbox", "sender_copies", "outbox", "dlq")] == [1, 1, 0, 0]
    assert delivered["inbox"][0][1] == int(acknowledged)
    assert _receipts(app, message_id) == 1
    booted.daemon.clock.advance(1_000)

    with monkeypatch.context() as fault:
        failed = _break_receipt_read(app, fault)
        again = app._response(frame)["result"]

    assert failed == [message_id]
    assert again["messageId"] == message_id and again["deliveries"][0]["accepted"] is True
    assert _receipts(app, message_id) == 2
    assert _custody(app, message_id) == delivered
    added = {table: set(rows) - known[table] for table, rows in _rows(app).items()}
    assert added == {"inbox": {message_id}, "outbox": set(), "sender_copies": {message_id}}
    assert len(posts) - already_posted == int(target == BOUND_TARGET)


def test_a_program_error_in_a_keyed_receipt_read_is_not_hidden(booted: Booted, monkeypatch) -> None:
    def broken(message_id: str) -> Any:
        raise KeyError(message_id)

    monkeypatch.setattr(booted.app._inbox, "submission_result_for_message", broken)

    with pytest.raises(KeyError):
        _post(booted.app)


@pytest.mark.parametrize("change", [{}, {"message": "second text"}])
def test_an_unreadable_stored_copy_is_a_retryable_error(booted: Booted, monkeypatch, change) -> None:
    """GAMMA has no earlier send and comes first: it must not receive anything."""

    app = booted.app
    first = _post(app, (BETA, BOUND_TARGET))
    before = _rows(app)
    connect = sqlite3.connect
    refused: list[str] = []

    class Unreadable(sqlite3.Connection):
        def execute(self, statement: str, *args: Any) -> Any:
            if statement.startswith("SELECT * FROM sender_copies"):
                refused.append(statement)
                raise sqlite3.OperationalError("disk I/O error")
            return super().execute(statement, *args)

    with monkeypatch.context() as fault:
        fault.setattr(sqlite3, "connect", lambda *args, **options: connect(
            *args, **{**options, "factory": Unreadable}))
        with pytest.raises(ipc_errors.DaemonUnavailableError) as raised:
            _post(app, (GAMMA, BOUND_TARGET), **change)

    assert len(refused) == 1
    assert "unknown whether this content was sent before" in str(raised.value)
    assert "repeat the same call" in str(raised.value)
    assert _rows(app) == before
    again = _post(app, (BETA, BOUND_TARGET))
    assert [item["messageId"] for item in again["deliveries"]] == [
        item["messageId"] for item in first["deliveries"]
    ]


def test_a_program_error_in_the_comparison_is_not_hidden(booted: Booted, monkeypatch) -> None:
    app = booted.app
    _post(app)

    def broken(message_id: str, **_content: Any) -> Any:
        raise KeyError(message_id)

    monkeypatch.setattr(app._inbox, "compare_send", broken)

    with pytest.raises(KeyError):
        _post(app)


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
    mention = [booted.agent_id("alpha"), booted.agent_id("beta")]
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
        {"mentions": []}, {"mentions": mention[::-1]}, {"kind": "recap", "tags": ["release"]},
    ):
        error = group_refused(booted, "message.send", **{**content, **change})
        assert error.code == "INVALID_ARGUMENT", change
        assert "the new content was not sent" in str(error), change
    assert [entry["messageId"] for entry in messages(booted, group)] == written


def test_a_group_entry_without_its_body_is_compared_by_digest(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups import messages as group_messages

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    first = group_send(booted, group, "first text", key=KEY)
    read = group_messages._existing_read

    def without_bodies(*args: Any, **options: Any) -> Any:
        found, state = read(*args, **options)
        entries = tuple(
            replace(entry, body=b"", body_omitted="retention") if entry.system is None else entry
            for entry in found.entries
        )
        return replace(found, entries=entries), state

    monkeypatch.setattr(group_messages, "_existing_read", without_bodies)

    assert group_send(booted, group, "first text", key=KEY)["messageId"] == first["messageId"]
    error = group_refused(booted, "message.send", conversationId=group, message="second text",
                          summary="first text", idempotencyKey=KEY)
    assert error.code == "INVALID_ARGUMENT"
