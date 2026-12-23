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

    assert coordinator._cell.tell(object()).value == "accepted"
    _wait_until(
        lambda: coordinator._cell.snapshot().state is ActorState.RUNNING and coordinator._cell.snapshot().generation == 2,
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


def _source_completion_kinds() -> set[str]:
    import ast
    import mobe.core.domain.messaging.inbox.actor as actor

    kinds: set[str] = set()
    for path in Path(actor.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.keyword) and node.arg == "completion_kind" and isinstance(node.value, ast.Constant):
                kinds.add(node.value.value)
            if isinstance(node, ast.arguments):
                for arg, default in zip(node.kwonlyargs, node.kw_defaults):
                    if arg.arg == "completion_kind" and isinstance(default, ast.Constant):
                        kinds.add(default.value)
    return kinds


def test_every_sent_completion_kind_is_settled_after_a_restart() -> None:
    from mobe.core.domain.messaging.inbox.actor.internal import _REASSOCIATED_KINDS

    kinds = _source_completion_kinds()
    assert {"submit", "link_unknown_notice", "expiry_notice", "retry", "custody_retry"} <= kinds
    superseded_delivery_retries = {"retry", "custody_retry"}
    assert kinds - _REASSOCIATED_KINDS - superseded_delivery_retries == set()
