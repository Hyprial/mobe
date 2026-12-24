from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from mobe.core.edge.adapters.platform.lark import HarnessDelivery
from mobe.core.edge.adapters.platform.lark.contracts import reply_bridge
from mobe.core.edge.adapters.platform.lark.contracts.reply_bridge import (
    LarkReplyBridgeTransport,
    _InnerTransport,
    _ReplyMessage,
)
from mobe.core.domain.messaging.inbox import (
    DEFAULT_HOLD_TTL_MS,
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
    TerminalState,
)
from tests.daemon.inbox.authority.full_writer.support import (
    PARSED_PAYLOAD,
    _actor_host,
    _Events,
    _wait_until,
    stop_parsing,
)


class FakeAdapterReplyClient:
    def __init__(self, *, online: bool, accepts: bool = True) -> None:
        self.online = online
        self.accepts = accepts
        self.deliveries: list[tuple[str, HarnessDelivery]] = []

    def reply_online(self, adapter: str) -> bool:
        return self.online and adapter == "squire"

    def deliver_reply(self, adapter: str, delivery: HarnessDelivery) -> bool:
        self.deliveries.append((adapter, delivery))
        return self.accepts


def _reply(
    *,
    message_id: str = "msg-bridge-reply",
    payload: bytes | None = None,
    recipient: str = "adapter:lark:squire",
) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="lark:oc-group:oc-group",
        sender="agent:allen:mac:pi-worker",
        recipient=recipient,
        payload=payload
        or json.dumps(
            {"message": "pong", "replyTo": "msg-lark-inbound"},
            separators=(",", ":"),
        ).encode(),
        intent="reply",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        idempotency_key="reply:msg-lark-inbound",
        created_at_ms=1,
    )


def _service(
    tmp_path: Path, client: FakeAdapterReplyClient
) -> InboxService:
    transport = LarkReplyBridgeTransport(MemoryDeliveryTransport(), client)
    return InboxService(
        tmp_path / "inbox.sqlite3", transport, node_id="sender-daemon"
    )


def test_bridge_success_uses_adapter_native_reply_and_records_terminal_receipt(
    tmp_path: Path,
) -> None:
    client = FakeAdapterReplyClient(online=True)
    service = _service(tmp_path, client)

    result = service.submit(_reply(), now_ms=1_000)

    assert result.accepted is True and result.queued is False
    assert service.outbox_count() == 0
    [(adapter, delivery)] = client.deliveries
    assert adapter == "squire"
    assert delivery.delivery_id == "msg-bridge-reply"
    assert delivery.message_id == "msg-bridge-reply"
    assert delivery.reply_to == "msg-lark-inbound"
    assert delivery.from_actor.actor_id == "agent:allen:mac:pi-worker"
    assert delivery.text == "pong"
    [terminal] = service.delivery_status_records(
        "agent:allen:mac:pi-worker", message_id="msg-bridge-reply"
    )
    assert terminal.state is TerminalState.FETCHED
    assert terminal.holder == "sender-daemon"
    assert terminal.reason == "ACK_RECEIVED"
    service.close()


def test_bridge_success_dual_reads_the_current_adapter_lark_spelling(
    tmp_path: Path,
) -> None:
    """PAC NAMB efeeaf0a01ba dual-read: adapter:lark:squire reaches the same
    real LarkReplyBridgeTransport delivery path as adapter:lark:squire does
    in test_bridge_success_uses_adapter_native_reply_and_records_terminal_receipt
    above -- through the real InboxService, not a fake."""

    client = FakeAdapterReplyClient(online=True)
    service = _service(tmp_path, client)

    result = service.submit(_reply(recipient="adapter:lark:squire"), now_ms=1_000)

    assert result.accepted is True and result.queued is False
    assert service.outbox_count() == 0
    [(adapter, delivery)] = client.deliveries
    assert adapter == "squire"
    assert delivery.reply_to == "msg-lark-inbound"
    assert delivery.text == "pong"
    service.close()


def test_bridge_offline_is_durable_and_does_not_claim_delivery(
    tmp_path: Path,
) -> None:
    client = FakeAdapterReplyClient(online=False)
    service = _service(tmp_path, client)

    result = service.submit(_reply(), now_ms=1_000)

    assert result.accepted is True and result.queued is True
    assert service.outbox_count() == 1
    assert service.outbox_item("msg-bridge-reply").attempts == 0
    assert client.deliveries == []
    assert service.delivery_status_records("agent:allen:mac:pi-worker") == ()
    service.close()


def test_bridge_send_failure_retries_instead_of_acknowledging(
    tmp_path: Path,
) -> None:
    client = FakeAdapterReplyClient(online=True, accepts=False)
    service = _service(tmp_path, client)

    result = service.submit(_reply(), now_ms=1_000)

    assert result.accepted is True and result.queued is True
    assert service.outbox_item("msg-bridge-reply").attempts == 1
    assert len(client.deliveries) == 1
    assert service.delivery_status_records("agent:allen:mac:pi-worker") == ()
    service.close()


def test_bridge_delegates_receipt_free_system_notice() -> None:
    inner = MemoryDeliveryTransport()
    bridge = LarkReplyBridgeTransport(
        inner, FakeAdapterReplyClient(online=False)
    )
    notice = _reply(message_id="notice-1")

    assert bridge.deliver_notice("sender-node", notice) is True
    assert inner.notices == [("sender-node", notice)]


def test_legacy_stuck_reply_expires_observably_when_adapter_stays_offline(
    tmp_path: Path,
) -> None:
    client = FakeAdapterReplyClient(online=False)
    service = _service(tmp_path, client)
    # Production rows created before the bridge only contain `message`; their
    # `reply:<inbound-id>` idempotency key is the compatibility correlation.
    legacy = _reply(payload=b'{"message":"legacy pong"}')
    service.submit(legacy, now_ms=1_000)

    service.retry_due(now_ms=1_000 + DEFAULT_HOLD_TTL_MS + 1)

    assert service.outbox_count() == 0
    [terminal] = service.delivery_status_records(
        "agent:allen:mac:pi-worker", message_id="msg-bridge-reply"
    )
    assert terminal.state is TerminalState.EXPIRED
    assert terminal.holder == "sender-daemon"
    assert terminal.reason == "TTL_EXPIRED"
    service.close()


def test_legacy_stuck_reply_uses_idempotency_key_as_native_correlation(
    tmp_path: Path,
) -> None:
    client = FakeAdapterReplyClient(online=True)
    service = _service(tmp_path, client)
    legacy = _reply(payload=b'{"message":"legacy pong"}')

    result = service.submit(legacy, now_ms=1_000)

    assert result.accepted is True and result.queued is False
    [(_adapter, delivery)] = client.deliveries
    assert delivery.reply_to == "msg-lark-inbound"
    assert delivery.text == "legacy pong"
    [terminal] = service.delivery_status_records(
        "agent:allen:mac:pi-worker", message_id="msg-bridge-reply"
    )
    assert terminal.state is TerminalState.FETCHED
    assert terminal.reason == "ACK_RECEIVED"
    service.close()


def test_bridge_module_names_no_inbox_module() -> None:
    """The bridge type-hints against its own views; the inbox types are not imported."""
    tree = ast.parse(Path(reply_bridge.__file__).read_text(encoding="utf-8"))
    imported = []

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.append(node.module)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)

    assert not [name for name in imported if name and "domain.messaging" in name]


def test_local_views_are_the_members_the_bridge_reads() -> None:
    """A message missing one read field, or an inner missing one called member, is not a view."""
    message = _reply()
    read = ("intent", "payload", "idempotency_key", "sender", "message_id", "recipient")

    assert isinstance(message, _ReplyMessage)
    for field in read:
        stripped = SimpleNamespace(**{name: getattr(message, name) for name in read if name != field})
        assert not isinstance(stripped, _ReplyMessage), field
    assert isinstance(MemoryDeliveryTransport(), _InnerTransport)

    class _NoProgress:
        is_online = deliver = online_mailboxes = transfer_custody = deliver_notice = staticmethod(lambda *_: True)

    assert not isinstance(_NoProgress(), _InnerTransport)


def test_bridge_forwards_every_delegated_member_to_the_inner_transport() -> None:
    inner = MemoryDeliveryTransport()
    bridge = LarkReplyBridgeTransport(inner, FakeAdapterReplyClient(online=False))
    message = _reply(recipient="agent:allen:mac:pi-worker")

    assert bridge.is_online(message.recipient) is inner.is_online(message.recipient)
    assert bridge.online_mailboxes() == inner.online_mailboxes()
    assert bridge.deliver_notice("node-a", message) is True
    assert bridge.deliver_progress("node-b", message) is True
    assert [node for node, _ in inner.notices] == ["node-a"]
    assert [node for node, _ in inner.progress_events] == ["node-b"]


def test_bridge_refuses_custody_transfer_for_a_lark_reply_address() -> None:
    inner = MemoryDeliveryTransport()
    bridge = LarkReplyBridgeTransport(inner, FakeAdapterReplyClient(online=False))

    assert bridge.transfer_custody("mailbox-a", _reply()) is False
    assert inner.custody_transfers == []
    non_bridge = _reply(recipient="agent:allen:mac:pi-worker")
    bridge.transfer_custody("mailbox-a", non_bridge)
    assert [item[1] for item in inner.custody_transfers] == [non_bridge.message_id]


def test_a_reply_that_is_not_parsed_is_read_as_opaque(tmp_path: Path, monkeypatch) -> None:
    client = FakeAdapterReplyClient(online=False)
    database = tmp_path / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, LarkReplyBridgeTransport(MemoryDeliveryTransport(), client), _Events(),
        actor_host=_actor_host(), node_id="sender-daemon",
    )
    facade = DeliveryCustodyFacade(coordinator, database)
    try:
        for index, payload in enumerate((None, PARSED_PAYLOAD, None)):
            reply = _reply(message_id=f"reply-{index}", payload=payload)
            assert facade.submit(replace(reply, idempotency_key=f"reply:question-{index}"), now_ms=10).queued
        stop_parsing(monkeypatch, PARSED_PAYLOAD)
        client.online = True
        assert facade.wake_outbox_recipient(reply.recipient, now_ms=11)
        facade.retry_due(now_ms=12)
        _wait_until(lambda: len(client.deliveries) == 2)
        assert {delivery.message_id for _, delivery in client.deliveries} == {"reply-0", "reply-2"}
    finally:
        assert coordinator.drain(2).complete
