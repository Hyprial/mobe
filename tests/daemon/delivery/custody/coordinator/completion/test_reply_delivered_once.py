"""One reply is sent once when its actor restarts during or after the send (#2226).

The actor is real; only the external reply client is a stand-in. Every order is
forced by events: the actor stays on an earlier command, or inside the result, until
the I/O worker has decided at its completion deadline what to do with that result.

A result kept for a busy actor must not hold its I/O worker once that actor stops:
it is handed off then, and the reply is sent again as for any result the actor never
took. The tests of a failed send and of a row left by an earlier process are controls.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest

from mobe.core.domain.messaging.inbox.actor import (
    DeliveryCustodyCoordinator,
    DispatchIoCompleted,
    DispatchIoFailed,
    DispatchIoRequested,
    InboxAuthorityTimeout,
)
from mobe.core.domain.messaging.inbox.actor.events import ReassociateIoCompletion, ReconcileIoHandoffs
from mobe.core.domain.messaging.inbox.authority import DeliveryCustodyFacade
from mobe.core.domain.messaging.inbox.contracts.ports import (
    CloseInboxCommand,
    InboxClosed,
    RetryDueCommand,
    RetryIoCompleted,
    SubmissionCompleted,
    SubmitMessageCommand,
)
from mobe.core.domain.messaging.inbox.memory import MemoryDeliveryTransport
from mobe.core.edge.adapters.platform.lark.contracts.reply_bridge import LarkReplyBridgeTransport
from mobe.core.engine import ActorState, AdmissionResult
from mobe.kernel import ActorCell
from mobe.kernel.impl.contracts.ports import PortAdmission

from ..support import _CompletionAdmissionHost, _Events, _actor_host, _message, _wait_until
from .test_link_notice import _restart

_WATCHDOG_SECONDS = 10.0
_ACTOR = "agent:e2e:node:squire"
_ADAPTER = "adapter:lark:e2e"
_PEER = "agent:owner:node-b:bob"
_MAILBOX = "node-m"
_SOURCE = replace(_message("om-inbound"), sender=_ADAPTER, recipient=_ACTOR, intent="request")
_REPLY = replace(
    _message("lark-reply"), sender=_ACTOR, recipient=_ADAPTER, intent="reply", idempotency_key="reply:om-inbound",
)
_CORRELATION = f"inbox:reply-submit:{_REPLY.message_id}"
_DEADLINE = "completion-admission-deadline"


class _ReplyClient:
    """The first send waits for ``release`` and then ends as told; later sends succeed."""

    def __init__(self, first: bool | Exception) -> None:
        self.first = first
        self.entered, self.release = Event(), Event()
        self.calls: list[str] = []

    def reply_online(self, _adapter: str) -> bool:
        return True

    def deliver_reply(self, _adapter: str, delivery) -> bool:  # type: ignore[no-untyped-def]
        return self.send(delivery.delivery_id)

    def send(self, message_id: str) -> bool:
        self.calls.append(message_id)
        if len(self.calls) > 1:
            return True
        self.entered.set()
        assert self.release.wait(_WATCHDOG_SECONDS)
        if isinstance(self.first, Exception):
            raise self.first
        return self.first


class _MailboxTransport(MemoryDeliveryTransport):
    """The recipient is offline; one mailbox takes the reply into custody."""

    def __init__(self, client: _ReplyClient) -> None:
        super().__init__()
        self.client = client
        self.advertise_mailbox(_MAILBOX)

    def transfer_custody(self, mailbox: str, message) -> bool:  # type: ignore[no-untyped-def]
        assert mailbox == _MAILBOX
        return self.client.send(message.message_id)


class _Bench:
    def __init__(self, database: Path, client: _ReplyClient, *, host=None, transport=None, **options) -> None:  # type: ignore[no-untyped-def]
        self.client, self.events = client, _Events()
        self.host = _actor_host() if host is None else host
        self.coordinator = DeliveryCustodyCoordinator(
            database, transport or LarkReplyBridgeTransport(MemoryDeliveryTransport(), client),
            self.events, actor_host=self.host, **options,
        )
        self.facade = DeliveryCustodyFacade(self.coordinator, database)
        self.worker = self.coordinator._io_worker
        self.queued, self.decided = Event(), Event()
        self.paused, self.resume = Event(), Event()
        self.decisions: list[tuple[str, bool]] = []
        self.crash = False
        self._hand_off = self.worker._handoff_sink
        self.worker._handoff_sink = self._observe_decision

    def _observe_decision(self, request, completion, reason: str) -> bool:  # type: ignore[no-untyped-def]
        handed_off = self._hand_off(request, completion, reason)
        self.decisions.append((reason, handed_off))
        self.decided.set()
        return handed_off

    def _observe_queued_result(self, cell: ActorCell, command: object) -> AdmissionResult | None:
        if not isinstance(command, (DispatchIoCompleted, DispatchIoFailed, ReassociateIoCompletion)):
            return None
        admission = ActorCell.tell(cell, command)
        if admission is AdmissionResult.ACCEPTED:
            self.queued.set()
        return admission

    def submit(self, now_ms: int = 10, peer: str = _ADAPTER) -> None:
        source = replace(_SOURCE, created_at_ms=now_ms, sender=peer)
        reply = replace(_REPLY, created_at_ms=now_ms, recipient=peer)
        assert self.facade.receive(source, now_ms=now_ms).acknowledged
        command = SubmitMessageCommand(_CORRELATION, reply, now_ms=now_ms)
        assert self.coordinator.submit(command) is PortAdmission.ACCEPTED
        assert self.client.entered.wait(_WATCHDOG_SECONDS)

    def _pause(self) -> None:
        self.paused.set()
        assert self.resume.wait(_WATCHDOG_SECONDS)

    def pause_on_an_earlier_command(self) -> None:
        """Keep the actor busy, so a result sent to it now waits in its mailbox."""

        self.host.intercept_tell(self._observe_queued_result)
        handler = self.coordinator._active_handler
        assert handler is not None
        handle = handler._handle

        def held(command: object) -> None:
            if isinstance(command, ReconcileIoHandoffs) and command.correlation_id == "earlier":
                self._pause()
                if self.crash:
                    raise RuntimeError("injected failure of the earlier command")
            handle(command)

        handler._handle = held
        assert self.coordinator._cell.tell(ReconcileIoHandoffs("earlier")) is AdmissionResult.ACCEPTED
        assert self.paused.wait(_WATCHDOG_SECONDS)

    def pause_inside_the_result(self) -> None:
        """Stop the actor after it has begun the result and before it applies it."""

        handler = self.coordinator._active_handler
        assert handler is not None
        reassociate = handler._reassociate_io_completion

        def held(command: ReassociateIoCompletion) -> bool:
            self._pause()
            return reassociate(command)

        handler._reassociate_io_completion = held

    def settle(self) -> None:
        """Let the actor go on and wait until worker and mailbox are empty."""

        self.resume.set()
        _wait_until(lambda: self.worker._pending == 0, timeout=_WATCHDOG_SECONDS)
        assert self.coordinator._wait_state_idle(time.monotonic() + _WATCHDOG_SECONDS)

    def keep_a_queued_result(self) -> None:
        """Queue the result behind a busy actor until the worker's deadline has passed."""

        self.pause_on_an_earlier_command()
        self.client.release.set()
        assert self.queued.wait(_WATCHDOG_SECONDS)
        assert self.decided.wait(_WATCHDOG_SECONDS)

    def retry_in_flight(self, now_ms: int = 10) -> None:
        """Run the periodic retry while the first send is still in the client."""

        coordinator = self.coordinator
        retry = RetryDueCommand("retry-in-flight", coordinator.generation, coordinator.version, now_ms)
        assert coordinator.submit(retry) is PortAdmission.ACCEPTED
        _wait_until(lambda: any(
            isinstance(event, (RetryIoCompleted, DispatchIoRequested)) and event.correlation_id == "retry-in-flight"
            for event in self.events.snapshot()
        ))

    def pending_sources(self) -> list[str]:
        return [message.message_id for message in self.facade.pending_messages(_ACTOR, now_ms=10)]

    def handoffs(self) -> list[DispatchIoFailed]:
        return [
            event for event in self.events.snapshot()
            if isinstance(event, DispatchIoFailed) and event.code == "COMPLETION_DURABLY_HANDED_OFF"
        ]

    def assert_sent_once(self) -> None:
        assert self.client.calls == [_REPLY.message_id]
        assert self.facade.outbox_count() == 0
        receipt = self.facade.reply_submission_result(_REPLY.message_id)
        assert receipt is not None and receipt.accepted and not receipt.queued
        assert self.handoffs() == []

    def close(self) -> None:
        self.resume.set()
        self.client.release.set()
        assert self.coordinator.drain(_WATCHDOG_SECONDS).complete


@pytest.fixture
def open_bench(tmp_path: Path):  # type: ignore[no-untyped-def]
    benches: list[_Bench] = []

    def open_(client: _ReplyClient, **options) -> _Bench:  # type: ignore[no-untyped-def]
        benches.append(_Bench(tmp_path / "inbox.sqlite3", client, **options))
        return benches[-1]

    yield open_
    for bench in benches:
        bench.close()


def test_a_result_queued_past_the_callers_wait_is_not_sent_again(open_bench) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True))
    assert bench.facade.receive(_SOURCE, now_ms=10).acknowledged
    outcomes: list[object] = []

    def submit() -> None:
        try:
            outcomes.append(bench.facade.submit(_REPLY, now_ms=10))
        except Exception as error:
            outcomes.append(error)

    caller = Thread(target=submit, daemon=True)
    caller.start()
    assert bench.client.entered.wait(_WATCHDOG_SECONDS)
    _restart(bench.coordinator)
    bench.keep_a_queued_result()
    caller.join(_WATCHDOG_SECONDS)
    [outcome] = outcomes
    assert isinstance(outcome, InboxAuthorityTimeout)
    assert bench.pending_sources() == [_SOURCE.message_id]

    bench.settle()
    bench.facade.retry_due(now_ms=10)
    bench.assert_sent_once()
    assert bench.pending_sources() == []


def test_a_retry_leaves_a_send_that_began_before_the_restart_alone(open_bench) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True))
    bench.submit()
    _restart(bench.coordinator)
    bench.retry_in_flight()
    bench.client.release.set()
    bench.settle()
    bench.assert_sent_once()
    assert bench.pending_sources() == []


def test_a_deadline_before_the_result_is_applied_does_not_hand_it_off(open_bench) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    bench.submit()
    _restart(bench.coordinator)
    bench.pause_inside_the_result()
    bench.client.release.set()
    assert bench.paused.wait(_WATCHDOG_SECONDS)
    assert bench.decided.wait(_WATCHDOG_SECONDS)
    bench.settle()
    assert any(
        isinstance(event, SubmissionCompleted) and event.correlation_id == _CORRELATION
        for event in bench.events.snapshot()
    )
    bench.assert_sent_once()
    assert bench.facade.ack(_ACTOR, _SOURCE.message_id).acknowledged


def test_a_deadline_after_the_result_is_applied_does_not_hand_it_off(open_bench) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    offer = bench.worker._completion_sink

    def settle_before_the_deadline_is_read(request, completion) -> AdmissionResult:  # type: ignore[no-untyped-def]
        admission = offer(request, completion)
        if admission is AdmissionResult.OVERLOADED:
            bench.resume.set()
            _wait_until(lambda: bench.coordinator._receipts.is_settled(request.receipt_token))
        return admission

    bench.worker._completion_sink = settle_before_the_deadline_is_read
    bench.submit()
    _restart(bench.coordinator)
    bench.pause_inside_the_result()
    bench.client.release.set()
    assert bench.decided.wait(_WATCHDOG_SECONDS)
    bench.settle()
    assert bench.decisions == [(_DEADLINE, False)]
    bench.assert_sent_once()


@pytest.mark.parametrize("first", [False, OSError("reply link down")], ids=["refused", "raised"])
def test_a_late_failed_send_is_sent_again(open_bench, first: bool | Exception) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(first), completion_deadline=0.05)
    bench.submit()
    _restart(bench.coordinator)
    bench.keep_a_queued_result()
    bench.settle()
    assert bench.decisions == [(_DEADLINE, True)]
    item = bench.facade.outbox_item_for_message(_REPLY.message_id)
    assert item is not None and item.attempts == 0
    assert bench.facade.reply_submission_result(_REPLY.message_id) is None
    assert bench.client.calls == [_REPLY.message_id]

    [retried] = bench.facade.retry_due(now_ms=10)
    assert retried.accepted and not retried.queued
    assert bench.client.calls == [_REPLY.message_id] * 2
    assert bench.coordinator.read_counts().outbox_count == 0
    assert bench.pending_sources() == []


def test_a_new_process_sends_an_unfinished_row_again(open_bench) -> None:  # type: ignore[no-untyped-def]
    client = _ReplyClient(True)
    earlier = open_bench(client, host=_CompletionAdmissionHost(closed=True))
    earlier.submit()
    client.release.set()
    earlier.settle()
    assert earlier.decisions == [("state-actor-closed", True)]
    assert earlier.coordinator.drain(_WATCHDOG_SECONDS).complete

    later = open_bench(client)
    assert later.coordinator.read_counts().outbox_count == 1
    assert later.pending_sources() == [_SOURCE.message_id]
    [retried] = later.facade.retry_due(now_ms=10)
    assert retried.accepted and not retried.queued
    assert client.calls == [_REPLY.message_id] * 2
    assert later.coordinator.read_counts().outbox_count == 0
    assert later.facade.reply_submission_result(_REPLY.message_id) is None
    assert later.pending_sources() == []


def test_a_busy_actor_without_a_restart_does_not_lose_the_result(open_bench) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    bench.submit()
    bench.keep_a_queued_result()
    bench.settle()
    bench.facade.retry_due(now_ms=10)
    bench.assert_sent_once()
    assert bench.coordinator.generation == 1
    assert bench.pending_sources() == [_SOURCE.message_id]
    assert bench.facade.ack(_ACTOR, _SOURCE.message_id).acknowledged


def test_a_failed_send_from_before_the_restart_becomes_due_again(open_bench) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(False))
    now_ms = time.time_ns() // 1_000_000
    bench.submit(now_ms)
    _restart(bench.coordinator)
    bench.retry_in_flight(now_ms)
    bench.client.release.set()
    bench.settle()
    assert bench.client.calls == [_REPLY.message_id]
    item = bench.facade.outbox_item_for_message(_REPLY.message_id)
    assert item is not None and item.attempts == 1
    assert now_ms < item.next_attempt_ms < item.expires_at_ms
    [retried] = bench.facade.retry_due(now_ms=item.next_attempt_ms)
    assert retried.accepted and not retried.queued
    assert bench.client.calls == [_REPLY.message_id] * 2
    assert bench.facade.outbox_count() == 0


@pytest.mark.parametrize(
    "state", [ActorState.RESTART_PENDING, ActorState.QUARANTINED, ActorState.STOPPED],
    ids=["restart-pending", "quarantined", "stopped"],
)
@pytest.mark.parametrize("restart", [False, True], ids=["same-generation", "reassociated"])
def test_a_kept_result_is_handed_off_when_the_actor_stops(open_bench, restart: bool, state: ActorState) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    bench.submit()
    if restart:
        _restart(bench.coordinator)
    bench.keep_a_queued_result()
    assert bench.decisions == [(_DEADLINE, False)]
    bench.host.intercept_snapshot(lambda _cell, snapshot: replace(snapshot, state=state))
    try:
        _wait_until(lambda: bench.worker._pending == 0)
    finally:
        bench.host.intercept_snapshot(None)
    assert len(bench.handoffs()) == 1
    bench.settle()
    [retried] = bench.facade.retry_due(now_ms=10)
    assert retried.accepted and not retried.queued
    assert bench.client.calls == [_REPLY.message_id] * 2
    assert bench.facade.outbox_count() == 0


def test_another_restart_ends_a_kept_result(open_bench) -> None:  # type: ignore[no-untyped-def]
    """The worker may or may not see the pause of the restart; both ends are allowed."""

    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    bench.submit()
    _restart(bench.coordinator)
    bench.keep_a_queued_result()
    assert bench.decisions == [(_DEADLINE, False)]
    bench.crash = True
    bench.resume.set()
    _wait_until(lambda: bench.coordinator.generation == 3, timeout=_WATCHDOG_SECONDS)
    bench.settle()
    bench.facade.retry_due(now_ms=10)
    assert len(bench.client.calls) == 1 + len(bench.handoffs()) <= 2
    assert bench.facade.outbox_count() == 0
    assert bench.pending_sources() == []


def test_draining_the_worker_ends_a_kept_result(open_bench) -> None:  # type: ignore[no-untyped-def]
    client = _ReplyClient(True)
    earlier = open_bench(client, completion_deadline=0.05)
    earlier.submit()
    _restart(earlier.coordinator)
    earlier.keep_a_queued_result()
    assert earlier.decisions == [(_DEADLINE, False)]
    assert earlier.worker.drain(_WATCHDOG_SECONDS)
    assert earlier.decisions == [(_DEADLINE, False), ("drain-handoff-recheck", True)]
    assert len(earlier.handoffs()) == 1
    earlier.resume.set()
    assert earlier.coordinator.drain(_WATCHDOG_SECONDS).complete

    later = open_bench(client)
    [retried] = later.facade.retry_due(now_ms=10)
    assert retried.accepted and not retried.queued
    assert client.calls == [_REPLY.message_id] * 2


@pytest.mark.parametrize("restart", [False, True], ids=["same-generation", "reassociated"])
def test_a_close_behind_a_kept_result_completes(open_bench, restart: bool) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    bench.submit()
    if restart:
        _restart(bench.coordinator)
    bench.keep_a_queued_result()
    assert bench.coordinator.submit(CloseInboxCommand("close")) is PortAdmission.ACCEPTED
    assert not bench.coordinator.drain(0.05).complete
    bench.resume.set()
    assert bench.coordinator.drain(_WATCHDOG_SECONDS).complete
    assert any(isinstance(event, InboxClosed) for event in bench.events.snapshot())
    bench.assert_sent_once()


def test_a_reply_taken_into_custody_late_is_handed_over_once(open_bench) -> None:  # type: ignore[no-untyped-def]
    client = _ReplyClient(True)
    bench = open_bench(client, transport=_MailboxTransport(client), completion_deadline=0.05)
    bench.submit(peer=_PEER)
    _restart(bench.coordinator)
    bench.keep_a_queued_result()
    bench.settle()
    bench.facade.retry_due(now_ms=10)
    bench.assert_sent_once()
    receipt = bench.facade.reply_submission_result(_REPLY.message_id)
    assert receipt is not None and receipt.custody_mailbox == _MAILBOX
    assert bench.pending_sources() == []


def test_a_kept_result_does_not_wait_for_its_receipt_again(open_bench, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    bench = open_bench(_ReplyClient(True), completion_deadline=0.05)
    bench.submit()
    _restart(bench.coordinator)
    bench.keep_a_queued_result()
    assert bench.decisions == [(_DEADLINE, False)]
    receipts = bench.coordinator._receipts
    wait, timeouts = receipts.wait, []

    def observe(token: str, timeout: float):  # type: ignore[no-untyped-def]
        timeouts.append(timeout)
        return wait(token, timeout)

    monkeypatch.setattr(receipts, "wait", observe)
    _wait_until(lambda: len(timeouts) >= 3)
    assert set(timeouts) == {0.0}
    bench.settle()
    bench.assert_sent_once()
    assert receipts._kept == set()
