"""A real daemon and durable inbox for conversation-history and send tests.

The participants are registered agents brought online as members.  The
remote-delivery helpers use a second durable inbox as the peer node: the
sender's own store receives no inbox row and the delivered outbox row is
deleted, the cross-node shape that used to erase the sender's copy.

Decision (2026-12-10): ``message.history`` is retired; ``_history`` reads
``conversations.history``, which addresses one conversation cell (the ``c.``
id of a pair of ends and the send-side ``conversationId``).  ``_cell`` mints
that id the way the recorder keys it under the local owner.  The bare
``InboxService`` has no grouped read, so the harness gives it the one the
delivery facade serves (``inbox.history.conversation_groups`` on a read-only
connection).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import (
    daemon_dependencies as _deep_module_daemon_dependencies,
)
from mobe.core.domain.messaging.conversations import conversation_cell_id
from mobe.core.domain.messaging.conversations.keys import direct_key
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
)
from mobe.core.domain.messaging.inbox.authority.read import InboxReadProjection
from mobe.core.domain.messaging.inbox.history import conversation_groups
from tests.support.members import bring_member_online

OWNER = "op"
NODE = "node-1"
ACTOR_NAME = "worker-b"
SESSION = "session-worker-b"
READER_NAME = "reader"
READER_SESSION = "session-reader"
OTHER_NAME = "other"
OTHER_SESSION = "session-other"
REMOTE_READER = f"agent:{OWNER}:node-2:{READER_NAME}"
CONVERSATION = "conversation-history"
OTHER_CONVERSATION = "conversation-other"


class _Presence:
    def online_actors(self) -> tuple[str, ...]:
        return ()

    def actor_online(self, _actor: str) -> bool:
        return False

    def online_mailboxes(self) -> tuple[str, ...]:
        return ()


class _Harnesses:
    def status(self) -> tuple[object, ...]:
        return ()


class _LoopbackTransport(MemoryDeliveryTransport):
    """Direct ``receive`` for online recipients; anything else stays queued."""

    def __init__(self) -> None:
        super().__init__()
        self.service: InboxService | None = None
        self.offline: set[str] = set()

    def is_online(self, recipient: str) -> bool:
        return recipient not in self.offline

    def deliver(self, message: InboxMessage) -> bool:
        assert self.service is not None
        return self.service.receive(message).accepted


class _RemoteNodeTransport(MemoryDeliveryTransport):
    """A receipt from a peer node's own durable store.

    The message is committed to the peer's inbox only; the sender's store
    never receives a row for it.  This is the cross-node shape, not the
    same-daemon loopback above.
    """

    def __init__(self, remote: InboxService) -> None:
        super().__init__()
        self.remote = remote
        self.deliveries = 0
        self.offline: set[str] = set()

    def is_online(self, recipient: str) -> bool:
        return recipient not in self.offline

    def deliver(self, message: InboxMessage) -> bool:
        self.deliveries += 1
        result = self.remote.receive(message)
        return result.accepted or result.acknowledged


@dataclass
class _HistoryHarness:
    """The daemon under test, its inbox and the participants' addresses.

    The participants are registered agents, so each is addressed at its
    official address (the ``a.`` id URI its record stores), never at its
    retired name URI.
    """

    app: DaemonApplication
    inbox: InboxService
    transport: _LoopbackTransport
    database: Path
    peers: list[InboxService]

    def address(self, name: str) -> str:
        agent = self.app.agents.get(name)
        assert agent is not None, name
        return agent.uri

    @property
    def actor(self) -> str:
        return self.address(ACTOR_NAME)

    @property
    def reader(self) -> str:
        return self.address(READER_NAME)

    @property
    def other(self) -> str:
        return self.address(OTHER_NAME)


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _HistoryHarness:
    yield from _harness(tmp_path, monkeypatch)


def _harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MOBE_SENDER_AUTH_MODE", "enforce")
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        node_id=NODE,
        owner=OWNER,
        **_deep_module_daemon_dependencies(),
    )
    database = tmp_path / "inbox.sqlite3"
    transport = _LoopbackTransport()
    inbox = InboxService(database, transport)
    transport.service = inbox
    reads = InboxReadProjection(database)
    monkeypatch.setattr(
        inbox,
        "conversation_groups",
        lambda participant: reads.read(
            lambda connection: conversation_groups(connection, participant=participant)
        ),
        raising=False,
    )
    app._inbox = inbox
    app._presence = _Presence()  # type: ignore[assignment]
    app._harnesses = _Harnesses()  # type: ignore[assignment]
    harness = _HistoryHarness(app, inbox, transport, database, [])
    try:
        app.handle("agent.create", {"name": ACTOR_NAME})
        app.handle("agent.create", {"name": READER_NAME})
        app.handle("agent.create", {"name": OTHER_NAME})
        for name, session in (
            (ACTOR_NAME, SESSION),
            (READER_NAME, READER_SESSION),
            (OTHER_NAME, OTHER_SESSION),
        ):
            bring_member_online(app, name, session, cwd=workspace)
        yield harness
    finally:
        for peer in harness.peers:
            peer.close()
        app._harnesses = None
        try:
            app._close()
        finally:
            app._close_home_lease()


def _deliver(
    harness: _HistoryHarness,
    message_id: str,
    *,
    sender: str | None = None,
    recipient: str | None = None,
    conversation: str = CONVERSATION,
    intent: str = "request",
    text: str | None = None,
    created_at_ms: int = 1000,
) -> InboxMessage:
    message = InboxMessage(
        message_id=message_id,
        conversation_id=conversation,
        sender=sender or harness.reader,
        recipient=recipient or harness.actor,
        payload=json.dumps(
            {"message": text if text is not None else message_id},
            separators=(",", ":"),
        ).encode(),
        intent=intent,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=created_at_ms,
    )
    result = harness.inbox.receive(message)
    assert result.accepted, result
    return message


def _cell(a: str, b: str, conversation: str = CONVERSATION) -> str:
    """The ``c.`` id of the conversation between *a* and *b*."""

    key = direct_key(a, b)
    assert key is not None, (a, b)
    return conversation_cell_id(f"user:{OWNER}", key.id, conversation)


def _history(
    harness: _HistoryHarness,
    *,
    actor: str | None = None,
    session: str | None = SESSION,
    peer: str | None = None,
    conversation: str = CONVERSATION,
    cell: str | None = None,
    **params: object,
) -> dict:
    """One ``conversations.history`` page read over IPC.

    The cell is *cell*, else the conversation between the caller and *peer*
    (the reader, or the actor when the reader is the caller).
    """

    caller = actor or harness.actor
    if cell is None:
        other = peer or (harness.actor if caller == harness.reader else harness.reader)
        cell = _cell(caller, other, conversation)
    request: dict[str, object] = {"from": caller, "conversationId": cell, **params}
    if session is not None:
        request["sessionRef"] = session
    return harness.app.handle(
        "conversations.history", request, _trusted_message_origin="ipc"
    )


def _ids(page: dict) -> list[str]:
    return [entry["messageId"] for entry in page["entries"]]


def _remote_delivery(
    harness: _HistoryHarness, tmp_path: Path
) -> _RemoteNodeTransport:
    """Wire the sender's inbox to a separate durable peer node."""

    peer = InboxService(
        tmp_path / "peer-inbox.sqlite3", MemoryDeliveryTransport(),
    )
    harness.peers.append(peer)
    transport = _RemoteNodeTransport(peer)
    harness.inbox._transport = transport
    return transport


def _count(database: Path, table: str) -> int:
    connection = sqlite3.connect(database)
    try:
        return int(
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        )
    finally:
        connection.close()


def _submit_remote(
    harness: _HistoryHarness,
    message_id: str,
    *,
    intent: str = "request",
    created_at_ms: int,
    text: str | None = None,
    queued: bool = False,
) -> InboxMessage:
    message = InboxMessage(
        message_id=message_id,
        conversation_id=CONVERSATION,
        sender=harness.actor,
        recipient=REMOTE_READER,
        payload=json.dumps(
            {"message": text if text is not None else message_id},
            separators=(",", ":"),
        ).encode(),
        intent=intent,
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=created_at_ms,
    )
    result = harness.inbox.submit(message, now_ms=created_at_ms)
    assert result.accepted and result.queued is queued, result
    return message


def _send_remote(
    harness: _HistoryHarness,
    *,
    text: str,
    idempotency_key: str,
    to: str = REMOTE_READER,
) -> dict:
    result = harness.app.handle(
        "message.send",
        {
            "from": harness.actor,
            "sessionRef": SESSION,
            "to": [to],
            "message": text,
            "summary": text,
            "conversationId": CONVERSATION,
            "idempotencyKey": idempotency_key,
        },
        _trusted_message_origin="ipc",
    )
    assert result["ok"] is True, result
    return result
