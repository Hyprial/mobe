from __future__ import annotations

import threading
from pathlib import Path

import pytest
from mobe.core.engine import ActorState
from mobe.core.domain.messaging.inbox.actor import DeliveryCustodyCoordinator
from mobe.core.domain.messaging.inbox.contracts.api import InboxMessage
from mobe.core.domain.messaging.inbox.contracts.ports import CloseInboxCommand, ReceiveMessageCommand, SubmissionCompleted, SubmitMessageCommand
from mobe.kernel.impl.contracts.ports import PortAdmission

from ..support import _Events, _OnlineTransport, _UNBUDGETED_RESTART_WAIT_SECONDS, _actor_host, _close, _message, _wait_until

FAR_SENDER = "agent:op:far-node{index}:a.dddddddddddddddddddddddddd"


class _Logger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def log(self, _level: str, event: str, **fields: object) -> None:
        self.events.append((event, fields))


class _NoticeTransport(_OnlineTransport):
    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.fail = fail
        self.entered = threading.Semaphore(0)
        self.release = threading.Event()

    def deliver_notice(self, node: str, message: InboxMessage) -> bool:
        self.entered.release()
        assert self.release.wait(2.0)
        if self.fail:
            raise OSError("notice link down")
        return super().deliver_notice(node, message)


def _refused(message_id: str, index: int) -> InboxMessage:
    message = _message(message_id)
    return InboxMessage(**{**{f: getattr(message, f) for f in message.__dataclass_fields__}, "sender": FAR_SENDER.format(index=index)})


def _coordinator(tmp_path: Path, transport: _NoticeTransport, logger: _Logger) -> tuple[DeliveryCustodyCoordinator, _Events]:
    events = _Events()
    coordinator = DeliveryCustodyCoordinator(
        tmp_path / "inbox.sqlite3", transport, events, actor_host=_actor_host(),
        service_options={"recipient_claimed": lambda recipient: recipient != "agent:owner:node-b:bob", "logger": logger},
    )
    return coordinator, events


def _send_link_notices(coordinator: DeliveryCustodyCoordinator, transport: _NoticeTransport, count: int) -> None:
    for index in range(count):
        assert coordinator.submit(ReceiveMessageCommand(f"refuse-{index}", _refused(f"r{index}", index))) is PortAdmission.ACCEPTED
        assert transport.entered.acquire(timeout=1.0)


def _shut(coordinator: DeliveryCustodyCoordinator, transport: _NoticeTransport) -> None:
    transport.release.set()
    coordinator.submit(CloseInboxCommand("cleanup"))
    coordinator.drain(1.0)


def _restart(coordinator: DeliveryCustodyCoordinator) -> None:
    """Crash the actor and wait for its supervised restart, which has no custody budget."""

    generation = coordinator.generation + 1
    assert coordinator._cell.tell(object()).value == "accepted"
    _wait_until(
        lambda: coordinator._cell.snapshot().state is ActorState.RUNNING and coordinator._cell.snapshot().generation == generation,
        timeout=_UNBUDGETED_RESTART_WAIT_SECONDS,
    )


def _link_logs(logger: _Logger) -> list[tuple[str, dict[str, object]]]:
    return [item for item in logger.events if item[0] == "inbox.link_unknown_notice"]


@pytest.mark.parametrize("fail", [False, True], ids=["sent", "failed"])
def test_link_notice_settles_after_an_actor_restart(tmp_path: Path, fail: bool) -> None:
    transport, logger = _NoticeTransport(fail=fail), _Logger()
    coordinator, events = _coordinator(tmp_path, transport, logger)
    try:
        _send_link_notices(coordinator, transport, 1)
        _restart(coordinator)
        transport.release.set()
        _wait_until(lambda: len(_link_logs(logger)) == 1)
        assert _link_logs(logger)[0][1]["delivered"] is (not fail)
        assert coordinator.drain(1.0).complete is True
        _close(coordinator, events)
    finally:
        _shut(coordinator, transport)


def test_four_link_notices_after_a_restart_leave_delivery_running(tmp_path: Path) -> None:
    transport, logger = _NoticeTransport(), _Logger()
    coordinator, events = _coordinator(tmp_path, transport, logger)
    try:
        _send_link_notices(coordinator, transport, 4)
        _restart(coordinator)
        transport.release.set()
        _wait_until(lambda: len(_link_logs(logger)) == 4)
        assert coordinator.submit(SubmitMessageCommand("after", _message("m-after"), now_ms=10)) is PortAdmission.ACCEPTED
        _wait_until(lambda: any(isinstance(item, SubmissionCompleted) and item.correlation_id == "after" for item in events.snapshot()))
        assert coordinator.drain(1.0).complete is True
        _close(coordinator, events)
    finally:
        _shut(coordinator, transport)


@pytest.mark.parametrize("fail", [False, True], ids=["sent", "failed"])
def test_link_notice_without_restart_writes_no_rows_and_logs_once(tmp_path: Path, fail: bool) -> None:
    transport, logger = _NoticeTransport(fail=fail), _Logger()
    coordinator, events = _coordinator(tmp_path, transport, logger)
    try:
        _send_link_notices(coordinator, transport, 1)
        transport.release.set()
        _wait_until(lambda: len(_link_logs(logger)) == 1)
        assert coordinator.drain(1.0).complete is True
        counts = coordinator.read_counts()
        assert (counts.outbox_count, counts.custody_count) == (0, 0)
        assert [event for event, _ in logger.events if event.endswith("_notice")] == ["inbox.link_unknown_notice"]
        assert _link_logs(logger)[0][1]["delivered"] is (not fail)
        _close(coordinator, events)
    finally:
        _shut(coordinator, transport)


def _produce_completion_kind(coordinator, completion_kind):
    from dataclasses import replace

    from mobe.core.domain.messaging.alarm import Alarm
    from mobe.core.domain.messaging.inbox import DEFAULT_HOLD_TTL_MS
    from mobe.core.domain.messaging.inbox.authority.facade import DeliveryCustodyFacade
    from mobe.core.domain.messaging.inbox.contracts.ports import (
        AcceptCustodyCommand, EmitAlarmCommand, PruneInboxCommand, RetryCustodyCommand, RetryDueCommand, SubmitProgressCommand,
    )
    from mobe.core.domain.messaging.inbox.tracking.progress import ProgressEvent

    facade = DeliveryCustodyFacade(coordinator, coordinator._database)
    message = _message("source")
    if completion_kind == "submit":
        command = SubmitMessageCommand("producer", message, now_ms=10)
    elif completion_kind in {"retry", "alarm"}:
        if completion_kind == "alarm":
            message = replace(message, expires_at_ms=11)
        assert facade.submit(message, now_ms=10, defer_direct=True).queued
        command = RetryDueCommand("producer", coordinator.generation, coordinator.version, 11)
    elif completion_kind == "custody_retry":
        assert coordinator.submit(AcceptCustodyCommand("seed", message, mailbox_node="node-a", now_ms=10)) is PortAdmission.ACCEPTED
        _wait_until(lambda: coordinator.read_counts().custody_count == 1)
        command = RetryCustodyCommand("producer", coordinator.generation, coordinator.version, 11)
    elif completion_kind == "progress":
        progress = ProgressEvent("source", "c1", message.sender, "codex", "running", 1, 10, "working")
        command = SubmitProgressCommand("producer", progress, message.recipient)
    elif completion_kind == "explicit_alarm":
        alarm = Alarm("producer", message.message_id, message.conversation_id, message.sender, message.recipient, "expired", "agent")
        command = EmitAlarmCommand("producer", alarm, terminal=False)
    elif completion_kind == "expiry_notice":
        assert facade.receive(replace(message, recipient="agent:owner:node-b:carol"), now_ms=0).acknowledged
        command = PruneInboxCommand("producer", coordinator.generation, coordinator.version, DEFAULT_HOLD_TTL_MS)
    else:
        assert completion_kind == "link_unknown_notice"
        command = ReceiveMessageCommand("producer", _refused("source", 0))
    assert coordinator.submit(command) is PortAdmission.ACCEPTED


@pytest.mark.parametrize("failed", [False, True], ids=["completed", "failed"])
@pytest.mark.parametrize(
    ("io_kind", "completion_kind"),
    [("delivery", "submit"), ("delivery", "retry"), ("delivery", "custody_retry"),
     ("progress", "progress"), ("alarm", "alarm"), ("alarm", "explicit_alarm"),
     ("notice", "expiry_notice"), ("notice", "link_unknown_notice")],
)
def test_every_sent_completion_kind_is_settled_after_a_restart(tmp_path, monkeypatch, failed, io_kind, completion_kind):
    from mobe.core.domain.messaging.inbox.actor.coordinator import _RETRY_KINDS
    from mobe.core.domain.messaging.inbox.actor.custody import DeliveryCustody
    from mobe.core.domain.messaging.inbox.actor.events import (
        DispatchIoCompleted, DispatchIoFailed, DispatchIoRequested, DispatchOutcome, DispatchOutcomeKind,
    )
    from mobe.core.domain.messaging.inbox.actor.internal import _REASSOCIATED_KINDS

    transport, logger = _NoticeTransport(), _Logger()
    coordinator, events = _coordinator(tmp_path, transport, logger)
    entered = threading.Event()
    request_io = DeliveryCustody._request_io
    produced = []

    def record_producer(handler, request, *, completion_kind, **options):
        produced.append((request.kind, completion_kind))
        request_io(handler, request, completion_kind=completion_kind, **options)

    def execute(request):
        entered.set()
        assert transport.release.wait(2.0)
        if failed:
            raise SystemExit("dispatch failed")
        message_id = request.alarm.message_id if request.alarm else request.items[0].message.message_id
        return DispatchIoCompleted(
            request.correlation_id, request.generation, request.version,
            (DispatchOutcome(message_id, DispatchOutcomeKind.DELIVERED, recipient_online=True),),
            20, request.receipt_token,
        )

    monkeypatch.setattr(DeliveryCustody, "_request_io", record_producer)
    monkeypatch.setattr(coordinator._io_worker, "_execute", execute)
    try:
        _produce_completion_kind(coordinator, completion_kind)
        assert entered.wait(1.0)
        [(actual_io_kind, actual_completion_kind)] = produced
        assert actual_completion_kind in _REASSOCIATED_KINDS | _RETRY_KINDS
        assert (actual_io_kind, actual_completion_kind) == (io_kind, completion_kind)
        request = next(event for event in events.snapshot() if isinstance(event, DispatchIoRequested))
        assert request.completion_kind == actual_completion_kind
        _restart(coordinator)
        transport.release.set()
        assert coordinator.drain(1.0).complete
        results = [event for event in events.snapshot() if isinstance(event, (DispatchIoCompleted, DispatchIoFailed))]
        [result] = results
        if completion_kind in {"retry", "custody_retry"}:
            assert isinstance(result, DispatchIoFailed)
            assert result.code == "COMPLETION_DURABLY_HANDED_OFF"
        else:
            assert isinstance(result, DispatchIoFailed if failed else DispatchIoCompleted)
            assert result.receipt_token == request.receipt_token
            assert result.generation == 2
    finally:
        _shut(coordinator, transport)
