"""A stored message body that is not parsed is read as opaque.

Each row is stored first and the parser changes afterwards.
"""

from __future__ import annotations

from dataclasses import replace
import json

import pytest

from mobe.core.app.application.messaging.delivery.status_queries import _query_entry
from mobe.core.app.application.messaging.inbox_surface.blocks.policy import _direct_block
from mobe.core.app.runtime import DaemonEventBridge
from mobe.core.app.runtime.settlement import _notice_kind
from mobe.core.domain.messaging.conversations.record.kinds import direct_metadata
from mobe.core.domain.messaging.delivery import DEFAULT_BODY_RETENTION_MS, INVALID_TEXT_DIGEST, text_sha256
from mobe.core.domain.messaging.delivery.bodies import residue_payload
from mobe.core.runtime.harness.turn_delivery import InboxTurnHookInvoker, is_hook_request
from mobe.kernel import DISPATCH_MESSAGE_PREFIX
from tests.daemon.conversations.conversation_support import home_space, record_lines
from tests.daemon.conversations.test_recorder import CELL, _recorder
from tests.daemon.delivery.message.test_message_pending_wait import (
    READER,
    SESSION,
    _message,
    _reader,
    app as app,
    owned_applications as owned_applications,
)
from tests.daemon.inbox.authority.full_writer.support import PARSED_PAYLOAD, stop_parsing

TEXT = PARSED_PAYLOAD.decode()


def _rows(prefix="m", recipient=READER):
    return (
        _message(f"{prefix}-before", recipient=recipient),
        replace(_message(f"{prefix}-stored", recipient=recipient), payload=PARSED_PAYLOAD),
        _message(f"{prefix}-after", recipient=recipient),
    )


def _ids(rows):
    return {row.message_id for row in rows}


@pytest.fixture
def stored(app, monkeypatch):
    for row in _rows():
        assert app._inbox.receive(row).accepted
    stop_parsing(monkeypatch, PARSED_PAYLOAD)
    return app


def test_message_lists_read_an_unparsed_body_as_opaque(app, monkeypatch) -> None:
    for row in _rows(recipient=_reader(app)):
        assert app._inbox.receive(row).accepted
    stop_parsing(monkeypatch, PARSED_PAYLOAD)
    generation = app._inbox.generation
    listed = app.handle("message.pending.list", dict(SESSION))["messages"]
    queried = app.handle("message.query", {"from": "reader", "view": "inbox"})["entries"]
    assert {row["messageId"] for row in listed} == {row["messageId"] for row in queried} == _ids(_rows())
    assert app._inbox.generation == generation


def test_the_recorder_reads_an_unparsed_body_as_opaque(stored, tmp_path) -> None:
    recorder, fs, _ = _recorder(stored, tmp_path)
    result = recorder.run_once()
    assert (result.recorded, result.granted, result.failed) == (3, 3, False)
    assert {line["messageId"] for line in record_lines(fs, home_space(fs), CELL)} == _ids(_rows())


def test_body_retention_reads_an_unparsed_body_as_opaque(app, monkeypatch) -> None:
    generation = app._inbox.generation
    rows = _rows(f"{DISPATCH_MESSAGE_PREFIX}00000000-0000-4000-8000")
    for row in rows:
        assert app._inbox.receive(row).accepted
        assert app._inbox.ack(READER, row.message_id).acknowledged
    stop_parsing(monkeypatch, PARSED_PAYLOAD)
    app._inbox.prune_inbox(now_ms=10**15 + DEFAULT_BODY_RETENTION_MS)
    assert [app._inbox.retained_body(row.message_id) for row in rows] == [None] * 3
    assert app._inbox.generation == generation


def test_hook_replies_read_an_unparsed_body_as_opaque() -> None:
    callback = "agent:owner:node:_turn-hooks"
    answer = replace(
        _message("answer", intent="reply", recipient=callback), sender="agent:owner:node:handler",
        payload=b'{"message":"ok","replyTo":"hook-request:one"}',
    )
    body = json.dumps({**json.loads(PARSED_PAYLOAD), "replyTo": "other"}).encode()
    rows = [replace(_message("stored", recipient=callback), payload=body), answer]

    class Port:
        def pending_messages(self, actor):
            return tuple(rows)

        def ack(self, actor, message_id):
            pass

    invoker = InboxTurnHookInvoker(Port(), callback_actor=callback)  # type: ignore[arg-type]
    invoker._active_requests.add("hook-request:one")
    with pytest.MonkeyPatch.context() as patch:
        stop_parsing(patch, body)
        assert invoker._reply_and_sweep_stale("hook-request:one", answer.sender) is answer


@pytest.mark.parametrize("error", [RecursionError, ValueError])
def test_body_readers_use_their_opaque_result(monkeypatch, error) -> None:
    stop_parsing(monkeypatch, PARSED_PAYLOAD, error)
    message = _rows()[1]
    assert (residue_payload(PARSED_PAYLOAD), text_sha256(PARSED_PAYLOAD)) == (b"{}", INVALID_TEXT_DIGEST)
    assert direct_metadata(PARSED_PAYLOAD) == {}
    assert _notice_kind(message) is None
    assert DaemonEventBridge._stored_message_origin(message) is None
    assert DaemonEventBridge._message_text(message) == TEXT
    assert _query_entry(message, kind="message")["message"] == ""


def test_a_direct_block_shows_an_opaque_body_as_text(stored) -> None:
    block = _direct_block(stored, CELL, "m-stored", READER, PARSED_PAYLOAD, 1)
    assert (block.kind, block.base_message) == ("message", TEXT)


def test_a_hook_marker_in_an_opaque_body_is_not_a_hook_request(monkeypatch) -> None:
    body = json.dumps({**json.loads(PARSED_PAYLOAD), "turnHookRequest": True}).encode()
    message = replace(_message("stored"), payload=body)
    assert is_hook_request(message)
    stop_parsing(monkeypatch, body)
    assert not is_hook_request(message)


@pytest.mark.parametrize("error", [ValueError, RecursionError])
@pytest.mark.parametrize("reader", ["reply", "body", "group", "terminal", "notice-key", "notice-text", "dispatch", "hook", "alarm"])
def test_content_readers_keep_their_fallback(monkeypatch, reader, error):
    from mobe.core.app.application.messaging import maintenance
    from mobe.core.app.application.messaging.inbox_surface import queries, send_receipts
    from mobe.core.app.application.messaging.inbox_surface.groups import messages
    from mobe.core.app.composition import ports
    from mobe.core.app.runtime import forwards, settlement
    from mobe.core.runtime.harness.turn_delivery import service

    class AlarmPort:
        def deliver_alarm(self, *args, **kwargs):
            pytest.fail("unexpected alarm")

    message = _rows()[1]
    monkeypatch.setattr(ports, "lark_alarm_destination", lambda recipient: "adapter")
    _, alarm = ports.lark_human_alarm_legs(AlarmPort())
    stop_parsing(monkeypatch, PARSED_PAYLOAD, error)
    calls = {
        "reply": (lambda: send_receipts._payload_reply_to(message.payload), None),
        "body": (lambda: queries._MessageQueriesMixin._read_body_row(
            None, message, pending=True, fetched=False)["message"], TEXT),
        "group": (lambda: messages._row_group_message(message), None),
        "terminal": (lambda: forwards._notice_is_terminal(message), False),
        "notice-key": (lambda: settlement._in_channel_notice_key(message), (message.conversation_id, "")),
        "notice-text": (lambda: settlement._notice_text(message), str(message.payload)),
        "dispatch": (lambda: maintenance._MaintenanceMixin._dispatch_send_has_feature(None, message), False),
        "hook": (lambda: service._message_text(message), TEXT),
        "alarm": (lambda: alarm(message, "sample"), False),
    }
    call, expected = calls[reader]
    assert call() == expected


def test_notice_uses_the_body_when_it_cannot_render(monkeypatch):
    from mobe.core.app.runtime import settlement

    message = replace(_rows()[1], payload=b"{}")

    def refuse(*args, **kwargs):
        raise RecursionError("sample payload")

    monkeypatch.setattr(settlement.json, "dumps", refuse)
    assert settlement._notice_text(message) == str(message.payload)
