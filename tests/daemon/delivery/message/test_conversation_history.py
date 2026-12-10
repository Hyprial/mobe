"""``conversations.history`` over a real daemon and durable inbox.

The gap this pins: consumed inbox rows are retained by the store but no IPC
read exposed them, so a transcript lost every request once answered and
every reply once consumed.  The read returns the retained inbox rows (both
directions) plus undelivered outbox rows and sender copies, under the same
authenticated caller chain as the other message methods, paged without a
mode (version-1 cursor) or with ``mode=tail|older|after`` (version-2 cursor
bound to the conversation cell and the authenticated participant).

Decisions:
- S9-A: every participant is a daemon-launched member.  Another participant's
  session ref presented for the actor is refused with ``STALE_SESSION``.
- 2026-12-10: ``message.history`` is retired; these tests moved from it to
  ``conversations.history``, whose conversation is one pair of ends.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.authority.read import InboxReadProjection
from tests.daemon.delivery.message.history_support import (
    CONVERSATION,
    NODE,
    OTHER_CONVERSATION,
    OTHER_SESSION,
    OWNER,
    READER_SESSION,
    REMOTE_READER,
    SESSION,
    _cell,
    _count,
    _deliver,
    _HistoryHarness,
    _history,
    _ids,
    _remote_delivery,
    _send_remote,
    _submit_remote,
    harness as harness,
)


def _ids_in_full(harness: _HistoryHarness, **params: object) -> list[str]:
    return _ids(_history(harness, limit=200, **params))


def _decode(cursor: str) -> dict:
    padded = cursor + "=" * (-len(cursor) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))


def _forge(participant: str, conversation_id: str, **overrides: object) -> str:
    payload: dict[str, object] = {
        "v": 1,
        "conversationId": conversation_id,
        "participant": participant,
        "createdAtMs": 2000,
        "messageId": "m-2",
    }
    payload.update(overrides)
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _forge_v2(participant: str, conversation_id: str, **overrides: object) -> str:
    return _forge(participant, conversation_id, **{"v": 2, "kind": "before", **overrides})


def _deliver_series(harness: _HistoryHarness, count: int) -> None:
    for index in range(1, count + 1):
        _deliver(harness, f"m-{index}", created_at_ms=index * 1000)


def _actor_cell(harness: _HistoryHarness, conversation: str = CONVERSATION) -> str:
    return _cell(harness.actor, harness.reader, conversation)


def test_history_keeps_consumed_requests_and_real_replies(
    harness: _HistoryHarness,
) -> None:
    _deliver(harness, "m-request", text="please answer", created_at_ms=1000)
    _deliver(harness, "m-acked", text="ack me", created_at_ms=2000)
    _deliver(harness, "m-pending", text="still pending", created_at_ms=3000)
    harness.inbox.receive_system_notice(
        InboxMessage(
            message_id="n-1",
            conversation_id=CONVERSATION,
            sender=f"system:mobe:{NODE}",
            recipient=harness.actor,
            payload=b'{"message":"system notice"}',
            intent="system",
            lifecycle=DeliveryLifecycle.ONLINE_ONLY,
            created_at_ms=1500,
        )
    )

    acknowledged = harness.app.handle(
        "message.ack",
        {"from": harness.actor, "sessionRef": SESSION, "messageId": "m-acked"},
    )
    assert acknowledged["acknowledged"] is True
    replied = harness.app.handle(
        "message.reply",
        {
            "from": harness.actor,
            "sessionRef": SESSION,
            "messageId": "m-request",
            "message": "the real reply",
            "summary": "the real reply",
        },
    )
    assert replied["replied"] is True
    assert replied["acknowledged"] is True
    reply_id = replied["replyMessageId"]

    pending_before = harness.inbox.pending_count(harness.actor)
    outbox_before = harness.inbox.outbox_count()
    page = _history(harness, limit=200)

    by_id = {entry["messageId"]: entry for entry in page["entries"]}
    assert {"m-request", "m-acked", "m-pending", reply_id} <= set(by_id)
    assert "n-1" not in by_id
    assert by_id["m-request"]["message"] == "please answer"
    assert by_id["m-request"]["intent"] == "request"
    assert by_id["m-request"]["from"] == harness.reader
    assert by_id["m-request"]["to"] == harness.actor
    assert by_id[reply_id]["intent"] == "reply"
    assert by_id[reply_id]["from"] == harness.actor
    assert by_id[reply_id]["to"] == harness.reader
    assert by_id[reply_id]["message"] == "the real reply"
    assert [entry["createdAtMs"] for entry in page["entries"]] == sorted(
        entry["createdAtMs"] for entry in page["entries"]
    )
    assert harness.inbox.pending_count(harness.actor) == pending_before
    assert harness.inbox.outbox_count() == outbox_before
    assert [notice.message_id for notice in harness.inbox.system_notices(harness.actor)] == [
        "n-1"
    ]


def test_history_is_scoped_to_the_authenticated_participant_and_conversation(
    harness: _HistoryHarness,
) -> None:
    _deliver(harness, "m-for-actor", created_at_ms=1000)
    _deliver(
        harness,
        "m-between-reader-and-other",
        recipient=harness.other,
        created_at_ms=2000,
    )
    _deliver(
        harness,
        "m-other-conversation",
        conversation=OTHER_CONVERSATION,
        created_at_ms=3000,
    )

    actor_page = _history(harness, limit=200)
    assert _ids(actor_page) == ["m-for-actor"]
    assert actor_page["legacyConversationId"] == CONVERSATION
    assert all(
        entry["conversationId"] == CONVERSATION for entry in actor_page["entries"]
    )
    assert _ids(
        _history(harness, conversation=OTHER_CONVERSATION, limit=200)
    ) == ["m-other-conversation"]

    reader_cell = _cell(harness.reader, harness.other)
    reader_page = _history(
        harness, actor=harness.reader, session=READER_SESSION, cell=reader_cell, limit=200
    )
    assert _ids(reader_page) == ["m-between-reader-and-other"]
    assert _ids(
        _history(harness, actor=harness.reader, session=READER_SESSION, limit=200)
    ) == ["m-for-actor"]

    other_page = _history(
        harness, actor=harness.other, session=OTHER_SESSION, cell=reader_cell, limit=200
    )
    assert _ids(other_page) == ["m-between-reader-and-other"]
    assert _history(harness, cell=reader_cell, limit=200)["entries"] == []


def test_history_cursor_is_opaque_and_bound_to_conversation_and_participant(
    harness: _HistoryHarness,
) -> None:
    for index in range(1, 5):
        _deliver(harness, f"m-{index}", created_at_ms=index * 1000)
    cell = _actor_cell(harness)
    other_cell = _actor_cell(harness, OTHER_CONVERSATION)

    first = _history(harness, limit=2)
    assert _ids(first) == ["m-1", "m-2"]
    cursor = first["nextCursor"]
    assert isinstance(cursor, str) and cursor
    assert cursor != "2000/m-2"

    rest = _history(harness, cursor=cursor, limit=2)
    assert _ids(rest) == ["m-3", "m-4"]
    assert rest["nextCursor"] is None

    with pytest.raises(DaemonRequestError) as wrong_conversation:
        _history(harness, cell=other_cell, cursor=cursor)
    assert wrong_conversation.value.code == "INVALID_ARGUMENT"

    with pytest.raises(DaemonRequestError) as wrong_participant:
        harness.app.handle(
            "conversations.history",
            {
                "from": f"user:{OWNER}",
                "onBehalfOf": harness.reader,
                "conversationId": cell,
                "cursor": cursor,
            },
            _trusted_message_origin="ipc",
        )
    assert wrong_participant.value.code == "INVALID_ARGUMENT"

    for forged in (
        _forge(harness.reader, cell),
        _forge(harness.actor, other_cell),
        _forge(harness.actor, CONVERSATION),
        _forge(harness.actor, cell, v=2),
        _forge(harness.actor, cell, createdAtMs=0),
        _forge(harness.actor, cell, createdAtMs=2**63),
        _forge(harness.actor, cell, createdAtMs=-1),
        _forge(harness.actor, cell, createdAtMs=True),
        _forge(harness.actor, cell, messageId=""),
        "not-a-cursor",
        "",
    ):
        with pytest.raises(DaemonRequestError) as refused:
            _history(harness, cursor=forged)
        assert refused.value.code == "INVALID_ARGUMENT"


def test_history_paginates_without_duplicates_or_gaps(
    harness: _HistoryHarness,
) -> None:
    for message_id, stamp in (
        ("m-5", 5000),
        ("m-2b", 2000),
        ("m-4", 4000),
        ("m-2a", 2000),
        ("m-1", 1000),
        ("m-3", 3000),
    ):
        _deliver(harness, message_id, created_at_ms=stamp)

    expected = _ids_in_full(harness)
    assert expected == ["m-1", "m-2a", "m-2b", "m-3", "m-4", "m-5"]

    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = _history(harness, limit=2, **({"cursor": cursor} if cursor else {}))
        seen.extend(_ids(page))
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert seen == expected
    assert len(seen) == len(set(seen))


def test_history_defaults_to_fifty_and_bounds_the_page(
    harness: _HistoryHarness,
) -> None:
    empty = _history(harness)
    assert empty["entries"] == []
    assert empty["nextCursor"] is None

    for index in range(51):
        _deliver(harness, f"m-{index:02d}", created_at_ms=1000 + index)

    default_page = _history(harness)
    assert len(default_page["entries"]) == 50
    assert default_page["nextCursor"] is not None
    full = _history(harness, limit=200)
    assert len(full["entries"]) == 51
    assert full["nextCursor"] is None

    for bad_limit in (0, 201, True, "5", 1.5):
        with pytest.raises(DaemonRequestError) as refused:
            _history(harness, limit=bad_limit)
        assert refused.value.code == "INVALID_ARGUMENT"

    for request in (
        {"from": harness.actor, "sessionRef": SESSION},
        {"from": harness.actor, "sessionRef": SESSION, "conversationId": ""},
        {"from": harness.actor, "sessionRef": SESSION, "conversationId": 7},
        {
            "from": harness.actor,
            "sessionRef": SESSION,
            "conversationId": _actor_cell(harness),
            "participants": [harness.reader],
        },
        {
            "from": harness.actor,
            "sessionRef": SESSION,
            "conversationId": _actor_cell(harness),
            "sender": harness.reader,
        },
        {
            "from": harness.actor,
            "sessionRef": SESSION,
            "conversationId": _actor_cell(harness),
            "cursor": 7,
        },
    ):
        with pytest.raises(DaemonRequestError) as refused:
            harness.app.handle(
                "conversations.history", request, _trusted_message_origin="ipc"
            )
        assert refused.value.code == "INVALID_ARGUMENT"


def test_history_requires_an_authenticated_ipc_caller_even_in_observe_mode(
    harness: _HistoryHarness,
) -> None:
    _deliver(harness, "m-1", created_at_ms=1000)
    cell = _actor_cell(harness)
    records: list[tuple[str, dict[str, object]]] = []
    harness.app._sender_auth_enforced = False  # type: ignore[attr-defined]
    harness.app._log = (  # type: ignore[method-assign]
        lambda _level, _component, event, **fields: records.append((event, fields))
    )

    with pytest.raises(DaemonRequestError) as unauthenticated:
        harness.app.handle(
            "conversations.history",
            {"from": harness.actor, "conversationId": cell},
            _trusted_message_origin="ipc",
        )
    assert unauthenticated.value.code == "SENDER_NOT_AUTHENTICATED"
    assert any(
        event == "send.sender_unauthenticated"
        and fields["method"] == "conversations.history"
        for event, fields in records
    )

    with pytest.raises(DaemonRequestError) as foreign:
        harness.app.handle(
            "conversations.history",
            {"from": harness.actor, "sessionRef": READER_SESSION, "conversationId": cell},
            _trusted_message_origin="ipc",
        )
    assert foreign.value.code == "STALE_SESSION"

    with pytest.raises(DaemonRequestError) as unresolved:
        harness.app.handle(
            "conversations.history",
            {"from": f"user:{OWNER}", "onBehalfOf": "ghost", "conversationId": cell},
            _trusted_message_origin="ipc",
        )
    assert unresolved.value.code == "SENDER_UNRESOLVED"

    page = harness.app.handle(
        "conversations.history",
        {"from": f"user:{OWNER}", "onBehalfOf": harness.actor, "conversationId": cell},
        _trusted_message_origin="ipc",
    )
    assert _ids(page) == ["m-1"]

    own = harness.app.handle(
        "conversations.history",
        {"from": f"user:{OWNER}", "conversationId": cell},
        _trusted_message_origin="ipc",
    )
    assert own["entries"] == []


def test_history_projects_sent_and_undelivered_sender_rows(
    harness: _HistoryHarness,
) -> None:
    def send(text: str, key: str) -> dict:
        return harness.app.handle(
            "message.send",
            {
                "from": harness.actor,
                "sessionRef": SESSION,
                "to": [harness.reader],
                "message": text,
                "summary": text,
                "conversationId": CONVERSATION,
                "idempotencyKey": key,
            },
            _trusted_message_origin="ipc",
        )

    assert send("hello reader", "history-send-1")["ok"] is True
    harness.transport.offline.add(harness.reader)
    assert send("still queued", "history-send-2")["ok"] is True
    assert harness.inbox.outbox_count() == 1

    page = _history(harness, limit=200)

    texts = {entry["message"]: entry for entry in page["entries"]}
    assert texts["hello reader"]["from"] == harness.actor
    assert texts["hello reader"]["to"] == harness.reader
    assert texts["still queued"]["from"] == harness.actor
    assert harness.inbox.outbox_count() == 1


def test_history_projects_one_copy_when_inbox_and_outbox_hold_the_same_id(
    harness: _HistoryHarness,
) -> None:
    harness.transport.offline.add(harness.reader)
    sent = harness.app.handle(
        "message.send",
        {
            "from": harness.actor,
            "sessionRef": SESSION,
            "to": [harness.reader],
            "message": "outbox copy",
            "summary": "outbox copy",
            "conversationId": CONVERSATION,
            "idempotencyKey": "history-dedupe",
        },
        _trusted_message_origin="ipc",
    )
    message_id = sent["messageId"]
    _deliver(
        harness,
        message_id,
        sender=harness.actor,
        recipient=harness.reader,
        text="inbox copy",
        created_at_ms=2000,
    )
    harness.inbox.ack(harness.reader, message_id)

    actor_page = _history(harness, limit=200)
    reader_page = _history(
        harness, actor=harness.reader, session=READER_SESSION, limit=200
    )
    for page in (actor_page, reader_page):
        matching = [
            entry for entry in page["entries"] if entry["messageId"] == message_id
        ]
        assert len(matching) == 1
        assert matching[0]["message"] == "inbox copy"


def test_history_reads_through_the_read_only_projection(
    harness: _HistoryHarness,
) -> None:
    _deliver(harness, "m-1", created_at_ms=1000)
    _deliver(harness, "m-2", created_at_ms=2000)
    assert harness.inbox.ack(harness.actor, "m-1").acknowledged

    projection = InboxReadProjection(harness.database)
    rows = projection.conversation_messages(
        harness.actor, CONVERSATION, after=None, limit=50
    )

    assert [row.message_id for row in rows] == ["m-1", "m-2"]
    assert all(isinstance(row, InboxMessage) for row in rows)
    assert rows[0].intent == "request"

    tail = projection.conversation_messages(
        harness.actor, CONVERSATION, after=(1000, "m-1"), limit=50
    )
    assert [row.message_id for row in tail] == ["m-2"]


def _remote(harness: _HistoryHarness, **params: object) -> dict:
    return _history(harness, peer=REMOTE_READER, **params)


def test_remote_delivered_send_stays_in_the_senders_history(
    harness: _HistoryHarness, tmp_path: Path
) -> None:
    transport = _remote_delivery(harness, tmp_path)
    sent = _send_remote(
        harness, text="hello remote", idempotency_key="remote-send-1"
    )
    message_id = sent["messageId"]
    assert sent["deliveries"][0]["queued"] is False
    assert transport.deliveries == 1

    assert _count(tmp_path / "peer-inbox.sqlite3", "inbox") == 1
    assert _count(harness.database, "inbox") == 0
    assert harness.inbox.outbox_count() == 0

    page = _remote(harness, limit=200)
    assert _ids(page) == [message_id]
    entry = page["entries"][0]
    assert entry["from"] == harness.actor
    assert entry["to"] == REMOTE_READER
    assert entry["message"] == "hello remote"


def test_remote_sender_copy_is_not_readable_by_other_participants(
    harness: _HistoryHarness, tmp_path: Path
) -> None:
    _remote_delivery(harness, tmp_path)
    sent = _send_remote(
        harness, text="sender only", idempotency_key="remote-send-2"
    )
    message_id = sent["messageId"]

    projection = InboxReadProjection(harness.database)
    assert [
        message.message_id
        for message in projection.conversation_messages(
            harness.actor, CONVERSATION, limit=50
        )
    ] == [message_id]
    assert (
        projection.conversation_messages(
            REMOTE_READER, CONVERSATION, limit=50
        )
        == ()
    )
    assert (
        projection.conversation_messages(harness.reader, CONVERSATION, limit=50) == ()
    )
    cell = _cell(harness.actor, REMOTE_READER)
    assert _ids(_history(harness, cell=cell, limit=200)) == [message_id]
    for actor, session in (
        (harness.reader, READER_SESSION),
        (harness.other, OTHER_SESSION),
    ):
        assert (
            _history(harness, actor=actor, session=session, cell=cell, limit=200)["entries"]
            == []
        )
        assert _history(harness, actor=actor, session=session, limit=200)["entries"] == []


def test_remote_history_reads_do_not_redeliver_or_mutate_state(
    harness: _HistoryHarness, tmp_path: Path
) -> None:
    transport = _remote_delivery(harness, tmp_path)
    sent = _send_remote(
        harness, text="read only", idempotency_key="remote-send-3"
    )
    message_id = sent["messageId"]
    assert _ids(_remote(harness, limit=200)) == [message_id]

    tables = ("inbox", "outbox", "sender_copies", "dlq", "custody", "dedup")
    before = {table: _count(harness.database, table) for table in tables}
    peer_database = tmp_path / "peer-inbox.sqlite3"
    assert _count(peer_database, "inbox") == 1

    for limit in (1, 5, 200):
        assert _ids(_remote(harness, limit=limit)) == [message_id]

    assert {table: _count(harness.database, table) for table in tables} == before
    assert transport.deliveries == 1
    assert _count(peer_database, "inbox") == 1

    harness.inbox.retry_due(now_ms=10**18)
    assert harness.inbox.outbox_count() == 0
    assert transport.deliveries == 1
    assert _count(peer_database, "inbox") == 1
    assert _ids(_remote(harness, limit=200)) == [message_id]


def test_remote_sent_copies_paginate_in_order_with_received_replies(
    harness: _HistoryHarness, tmp_path: Path
) -> None:
    _remote_delivery(harness, tmp_path)
    _submit_remote(harness, "m-remote-1", created_at_ms=1000, text="first")
    _submit_remote(harness, "m-remote-2", created_at_ms=2000, text="second")
    _deliver(
        harness,
        "m-inbound-reply",
        sender=REMOTE_READER,
        recipient=harness.actor,
        intent="reply",
        text="answer",
        created_at_ms=2500,
    )
    _submit_remote(harness, "m-remote-3", created_at_ms=3000, text="third")

    seen: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, object] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        page = _remote(harness, **params)
        seen.extend(_ids(page))
        cursor = page["nextCursor"]
        if cursor is None:
            break

    assert seen == ["m-remote-1", "m-remote-2", "m-inbound-reply", "m-remote-3"]
    assert len(seen) == len(set(seen))

    full = _remote(harness, limit=200)
    created = [entry["createdAtMs"] for entry in full["entries"]]
    assert created == sorted(created)


def test_remote_sender_copy_is_idempotent_across_replayed_sends(
    harness: _HistoryHarness, tmp_path: Path
) -> None:
    transport = _remote_delivery(harness, tmp_path)
    first = _send_remote(
        harness, text="once", idempotency_key="remote-idempotent"
    )
    second = _send_remote(
        harness, text="once", idempotency_key="remote-idempotent"
    )
    message_id = first["messageId"]
    assert second["messageId"] == message_id

    assert transport.deliveries == 2
    assert _count(tmp_path / "peer-inbox.sqlite3", "inbox") == 1
    assert _count(harness.database, "sender_copies") == 1
    assert _ids(_remote(harness, limit=200)) == [message_id]

    harness.inbox.retry_due(now_ms=10**18)
    assert harness.inbox.outbox_count() == 0
    assert _ids(_remote(harness, limit=200)) == [message_id]


def test_remote_sender_copies_do_not_consume_the_outbox_hold_cap(
    harness: _HistoryHarness, tmp_path: Path
) -> None:
    from mobe.core.domain.messaging.inbox.links.pull import HoldPolicy

    transport = _remote_delivery(harness, tmp_path)
    harness.inbox.hold_policy = HoldPolicy(max_items=2)
    for index in range(4):
        _submit_remote(
            harness, f"m-delivered-{index}", created_at_ms=1000 + index
        )
    assert harness.inbox.outbox_count() == 0
    assert _count(harness.database, "dlq") == 0

    transport.offline.add(REMOTE_READER)
    for index in range(2):
        _submit_remote(
            harness,
            f"m-queued-{index}",
            created_at_ms=2000 + index,
            queued=True,
        )
    assert harness.inbox.outbox_count() == 2
    assert _count(harness.database, "dlq") == 0
    assert _count(harness.database, "sender_copies") == 6

    history_ids = _ids(_remote(harness, limit=200))
    assert len(history_ids) == 6
    for index in range(4):
        assert f"m-delivered-{index}" in history_ids
    for index in range(2):
        assert f"m-queued-{index}" in history_ids


def test_tail_returns_the_newest_page_oldest_first_then_pages_older(
    harness: _HistoryHarness,
) -> None:
    _deliver_series(harness, 5)

    tail = _history(harness, mode="tail", limit=2)
    assert tail["mode"] == "tail"
    assert set(tail) >= {
        "ok",
        "conversationId",
        "mode",
        "entries",
        "headCursor",
        "nextOlderCursor",
    }
    assert _ids(tail) == ["m-4", "m-5"]
    assert tail["nextCursor"] is None
    head = _decode(tail["headCursor"])
    assert (head["messageId"], head["kind"], head["v"]) == ("m-5", "after", 2)
    older_cursor = tail["nextOlderCursor"]
    assert (_decode(older_cursor)["messageId"], _decode(older_cursor)["kind"]) == (
        "m-4",
        "before",
    )

    older = _history(harness, mode="older", cursor=older_cursor, limit=2)
    assert older["mode"] == "older"
    assert _ids(older) == ["m-2", "m-3"]
    assert _decode(older["headCursor"])["messageId"] == "m-5"
    assert _decode(older["nextOlderCursor"])["messageId"] == "m-2"

    oldest = _history(
        harness, mode="older", cursor=older["nextOlderCursor"], limit=2
    )
    assert _ids(oldest) == ["m-1"]
    assert oldest["nextOlderCursor"] is None
    assert _decode(oldest["headCursor"])["messageId"] == "m-5"


def test_tail_empty_page_and_limit_boundaries(
    harness: _HistoryHarness,
) -> None:
    empty = _history(harness, mode="tail")
    assert empty["mode"] == "tail"
    assert empty["entries"] == []
    assert empty["headCursor"] is None
    assert empty["nextCursor"] is None
    assert empty["nextOlderCursor"] is None

    for bad_limit in (0, 201, True, "5", 1.5):
        with pytest.raises(DaemonRequestError) as refused:
            _history(harness, mode="tail", limit=bad_limit)
        assert refused.value.code == "INVALID_ARGUMENT"

    for index in range(51):
        _deliver(harness, f"m-{index:02d}", created_at_ms=1000 + index)

    default_page = _history(harness, mode="tail")
    assert len(default_page["entries"]) == 50
    assert _ids(default_page) == [f"m-{index:02d}" for index in range(1, 51)]
    assert default_page["nextOlderCursor"] is not None

    full = _history(harness, mode="tail", limit=200)
    assert len(full["entries"]) == 51
    assert full["nextOlderCursor"] is None


@pytest.mark.parametrize("bad_mode", ["newest", "TAIL", "", 1, True, ["tail"]])
def test_unknown_mode_is_refused(
    harness: _HistoryHarness, bad_mode: object
) -> None:
    with pytest.raises(DaemonRequestError) as refused:
        _history(harness, mode=bad_mode)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_tail_refuses_a_cursor_and_older_after_require_one(
    harness: _HistoryHarness,
) -> None:
    _deliver_series(harness, 2)
    head = _history(harness, mode="tail")["headCursor"]

    with pytest.raises(DaemonRequestError) as tail_cursor:
        _history(harness, mode="tail", cursor=head)
    assert tail_cursor.value.code == "INVALID_ARGUMENT"

    for mode in ("older", "after"):
        with pytest.raises(DaemonRequestError) as missing:
            _history(harness, mode=mode)
        assert missing.value.code == "INVALID_ARGUMENT"

    with pytest.raises(DaemonRequestError) as malformed:
        _history(harness, mode="older", cursor="not-a-cursor")
    assert malformed.value.code == "INVALID_ARGUMENT"


def test_v2_cursor_is_bound_to_conversation_and_participant(
    harness: _HistoryHarness,
) -> None:
    _deliver_series(harness, 2)
    cell = _actor_cell(harness)
    other_cell = _actor_cell(harness, OTHER_CONVERSATION)
    cursor = _history(harness, mode="tail", limit=1)["nextOlderCursor"]
    assert cursor is not None

    with pytest.raises(DaemonRequestError) as wrong_conversation:
        _history(harness, mode="older", cursor=cursor, cell=other_cell)
    assert wrong_conversation.value.code == "INVALID_ARGUMENT"

    with pytest.raises(DaemonRequestError) as wrong_participant:
        harness.app.handle(
            "conversations.history",
            {
                "from": f"user:{OWNER}",
                "onBehalfOf": harness.reader,
                "conversationId": cell,
                "mode": "older",
                "cursor": cursor,
            },
            _trusted_message_origin="ipc",
        )
    assert wrong_participant.value.code == "INVALID_ARGUMENT"

    for forged in (
        _forge_v2(harness.actor, cell, kind="after"),
        _forge_v2(harness.actor, cell, kind="sideways"),
        _forge_v2(harness.actor, cell, v=3),
        _forge_v2(harness.actor, other_cell),
        _forge_v2(harness.reader, cell),
        _forge_v2(harness.actor, cell, createdAtMs=0),
        _forge_v2(harness.actor, cell, messageId=""),
        _forge_v2(harness.actor, cell, extra="field"),
    ):
        with pytest.raises(DaemonRequestError) as refused:
            _history(harness, mode="older", cursor=forged)
        assert refused.value.code == "INVALID_ARGUMENT"


def test_after_reads_only_newer_rows_and_pages_forward(
    harness: _HistoryHarness,
) -> None:
    _deliver_series(harness, 5)

    v1_page = _history(harness, limit=1)
    assert _ids(v1_page) == ["m-1"]
    after = _history(harness, mode="after", cursor=v1_page["nextCursor"], limit=2)
    assert after["mode"] == "after"
    assert _ids(after) == ["m-2", "m-3"]
    assert after["nextOlderCursor"] is None
    assert _decode(after["headCursor"])["messageId"] == "m-5"
    assert _decode(after["headCursor"])["kind"] == "after"
    next_cursor = after["nextCursor"]
    assert (_decode(next_cursor)["messageId"], _decode(next_cursor)["kind"]) == (
        "m-3",
        "after",
    )

    rest = _history(harness, mode="after", cursor=next_cursor, limit=2)
    assert _ids(rest) == ["m-4", "m-5"]
    assert rest["nextCursor"] is None
    assert _decode(rest["headCursor"])["messageId"] == "m-5"

    at_head = _history(
        harness, mode="after", cursor=rest["headCursor"], limit=2
    )
    assert at_head["entries"] == []
    assert at_head["nextCursor"] is None
    assert at_head["nextOlderCursor"] is None
    assert _decode(at_head["headCursor"])["messageId"] == "m-5"

    before_cursor = _history(harness, mode="tail", limit=2)["nextOlderCursor"]
    with pytest.raises(DaemonRequestError) as wrong_kind:
        _history(harness, mode="after", cursor=before_cursor)
    assert wrong_kind.value.code == "INVALID_ARGUMENT"

    with pytest.raises(DaemonRequestError) as v1_backwards:
        _history(harness, mode="older", cursor=v1_page["nextCursor"])
    assert v1_backwards.value.code == "INVALID_ARGUMENT"


def test_default_read_keeps_the_v1_cursor(
    harness: _HistoryHarness,
) -> None:
    _deliver_series(harness, 3)

    page = _history(harness, limit=2)
    assert set(page) == {
        "ok",
        "conversationId",
        "entries",
        "nextCursor",
        "legacyConversationId",
        "recordAvailable",
    }
    assert page["conversationId"] == _actor_cell(harness)
    assert _ids(page) == ["m-1", "m-2"]
    decoded = _decode(page["nextCursor"])
    assert decoded["v"] == 1
    assert set(decoded) == {
        "v",
        "conversationId",
        "participant",
        "createdAtMs",
        "messageId",
    }
    assert decoded["participant"] == harness.actor
    assert decoded["conversationId"] == _actor_cell(harness)

    rest = _history(harness, cursor=page["nextCursor"], limit=2)
    assert _ids(rest) == ["m-3"]
    assert rest["nextCursor"] is None


def test_all_modes_are_scoped_to_the_authenticated_participant(
    harness: _HistoryHarness,
) -> None:
    _deliver_series(harness, 3)
    _deliver(
        harness,
        "m-unrelated",
        sender=harness.other,
        recipient=harness.actor,
        created_at_ms=4000,
    )
    unrelated_cell = _cell(harness.actor, harness.other)

    assert _ids(_history(harness, cell=unrelated_cell, mode="tail", limit=10)) == [
        "m-unrelated"
    ]
    assert "m-unrelated" not in _ids(_history(harness, mode="tail", limit=10))
    assert _history(
        harness, actor=harness.reader, session=READER_SESSION,
        cell=unrelated_cell, mode="tail",
    )["entries"] == []

    reader_tail = _history(
        harness, actor=harness.reader, session=READER_SESSION, mode="tail", limit=2
    )
    assert _ids(reader_tail) == ["m-2", "m-3"]
    reader_older = _history(
        harness,
        actor=harness.reader,
        session=READER_SESSION,
        mode="older",
        cursor=reader_tail["nextOlderCursor"],
        limit=200,
    )
    assert _ids(reader_older) == ["m-1"]

    reader_v1 = _history(
        harness, actor=harness.reader, session=READER_SESSION, limit=1
    )
    reader_after = _history(
        harness,
        actor=harness.reader,
        session=READER_SESSION,
        mode="after",
        cursor=reader_v1["nextCursor"],
        limit=200,
    )
    assert _ids(reader_after) == ["m-2", "m-3"]
    for page in (reader_tail, reader_older, reader_after):
        assert "m-unrelated" not in _ids(page)


def test_system_class_comes_from_daemon_envelope_not_message_text(harness):
    _deliver(harness, 'workflow-generated', created_at_ms=1000)
    _deliver(harness, 'ordinary-user', created_at_ms=2000)
    page = _history(harness, mode='tail')
    assert [row['messageClass'] for row in page['entries']] == ['system', 'interaction']
    assert [row['messageClass'] for row in _history(harness)['entries']] == [
        'system', 'interaction',
    ]
