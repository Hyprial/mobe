"""actor_preserved_daemon_channel: registration scenarios.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted): the
register process-fence, partial-fence refusal, register arrival order and
unregister-then-register tests went with ``session.register`` and
``session.unregister``; the daemon-authoritative pending read and the system
notice listing keep running against a daemon-launched member.
"""

from __future__ import annotations
import threading
from dataclasses import replace
from pathlib import Path
import mobe.core.app.application as daemon_application

from .support import (
    FakeInbox,
    IPC_WAIT_SECONDS,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
    register_member,
    system_notice,
)
from tests.support.actor_hosts import new_actor_host


def test_channel_session_registration_and_pending_read_are_daemon_authoritative(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))

    registered = register_member(app)
    address = official_address(app)
    app._inbox.pending = replace(app._inbox.pending, recipient=address)
    result = app.handle(
        "message.pending.list", {"actor": "alice", "sessionRef": "session-1"}
    )

    assert registered == address
    assert result == {
        "ok": True,
        "daemonEpoch": app.epoch,
        "messages": [
            {
                "messageId": "message-1",
                "deliveryId": "message-1",
                "conversationId": "conversation-1",
                "from": "agent:bob",
                "to": address,
                "intent": "request",
                "kind": "message",
                "summary": None,
                "bodyBytes": len("durable body".encode()),
                "origin": {"via": "daemon"},
            }
        ],
    }
    assert app._inbox.fetches == []

    class RecordingTransport:
        def __init__(self) -> None:
            self.puts: list[tuple[str, bytes]] = []
            self.entered = threading.Event()
            self.release = threading.Event()
            self.published = threading.Event()

        def put(self, key: str, payload: bytes) -> None:
            assert app._inbox.fetches == [address]
            self.entered.set()
            assert self.release.wait(IPC_WAIT_SECONDS)
            self.puts.append((key, payload))
            self.published.set()

    transport = RecordingTransport()
    app._transport = transport  # type: ignore[assignment]
    app._fetch_receipt_publisher = daemon_application.FetchReceiptPublisher(transport, actor_host=new_actor_host())

    try:
        fetched = app.handle(
            "message.pending.list",
            {"actor": "alice", "sessionRef": "session-1", "fetched": True},
        )
        assert fetched["messages"] == result["messages"]
        assert app._inbox.fetches == [address]
        assert transport.entered.wait(IPC_WAIT_SECONDS)
        assert transport.puts == []  # fetch returned while native publication is blocked
    finally:
        transport.release.set()
    assert transport.published.wait(IPC_WAIT_SECONDS)
    assert transport.puts == [
        ("mobe/v1/fetch-receipt/agent:bob/message-1", b"ack")
    ]

    # The durable body is no longer a pending-row field; ``message.read_body``
    # carries it on demand.  Detach the receipt publisher first: this test's
    # RecordingTransport asserts the exact fetch list on every put, and a body
    # read legitimately records one more fetch of the same recipient.
    app._fetch_receipt_publisher = None
    body = app.handle(
        "message.read_body",
        {"actor": "alice", "sessionRef": "session-1", "messageId": "message-1"},
    )
    assert body["message"] == "durable body"
    assert body["summary"] is None
    assert body["bodyBytes"] == len("durable body".encode())


def test_system_notice_stays_listed_until_its_own_ack_without_fifo_settlement(
    tmp_path: Path,
) -> None:
    inbox = FakeInbox(pending_message(), (system_notice(),))
    app = application(tmp_path, inbox)
    register_member(app)

    first = app.handle(
        "message.pending.list", {"actor": "alice", "sessionRef": "session-1"}
    )
    second = app.handle(
        "message.pending.list", {"actor": "alice", "sessionRef": "session-1"}
    )

    assert [item["intent"] for item in first["messages"]] == ["system", "request"]
    assert first["messages"][0]["messageId"] == "notice-1"
    assert "original-1" in first["messages"][0]["summary"]
    assert [item["intent"] for item in second["messages"]] == ["system", "request"]
    assert second["messages"][0]["messageId"] == "notice-1"
    assert inbox.acks == []
