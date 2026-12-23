from __future__ import annotations

from collections import Counter
from dataclasses import replace
from threading import Event, Thread

import pytest

from mobe.core.domain.messaging.inbox.actor import DeliveryCustodyCoordinator
from mobe.core.domain.messaging.inbox.actor.events import (
    CompletionReceiptClaim,
    CompletionReceiptState,
    DispatchIoCompleted,
    DispatchIoFailed,
    DispatchIoKind,
    DispatchIoRequested,
    ReassociateIoCompletion,
)
from mobe.core.domain.messaging.inbox.authority.facade import DeliveryCustodyFacade, InboxAuthorityTimeout
from mobe.core.domain.messaging.inbox.contracts.ports import ReceiveMessageCommand, SubmissionCompleted, SubmitMessageCommand
from mobe.core.engine import ActorState, AdmissionResult
from mobe.kernel import ActorCell, PortAdmission

from ..support import _Events, _actor_host, _message, _wait_until
from .test_link_notice import _link_logs, _Logger, _NoticeTransport, _refused, _restart


class _Transport(_NoticeTransport):
    def deliver(self, message):
        self.entered.release()
        assert self.release.wait(2.0)
        return super().deliver(message)


class _Bench:
    def __init__(self, path, *, small):
        self.path = path
        self.transport = _Transport()
        self.events, self.logs, self.host = _Events(), _Logger(), _actor_host()
        self.coordinator = DeliveryCustodyCoordinator(
            path, self.transport, self.events, actor_host=self.host,
            service_options={"recipient_claimed": lambda _: False, "logger": self.logs},
            mailbox_capacity=1 if small else 128, io_capacity=1 if small else 32,
        )
        self.receipts = self.coordinator._receipts
        self.worker = self.coordinator._io_worker

    def submit(self, kind, index):
        message_id = f"m{index}"
        if kind == "notice":
            command = ReceiveMessageCommand(message_id, _refused(message_id, index))
        else:
            message = replace(_message(message_id), recipient=f"agent:owner:node-{index}:bob")
            command = SubmitMessageCommand(message_id, message)
        assert self.coordinator.submit(command) is PortAdmission.ACCEPTED
        assert self.transport.entered.acquire(timeout=1.0)

    def applied(self, kind):
        if kind == "notice":
            return [fields["messageId"] for _, fields in _link_logs(self.logs)]
        return [event.result.message_id for event in self.events.snapshot() if isinstance(event, SubmissionCompleted)]

    def requests(self):
        return [event for event in self.events.snapshot() if isinstance(event, DispatchIoRequested)]


@pytest.fixture
def bench(tmp_path, request):
    value = _Bench(tmp_path / "inbox.sqlite3", small=getattr(request, "param", True))
    try:
        yield value
    finally:
        value.transport.release.set()
        if not value.coordinator.drain(1.0).complete:
            assert value.host._host.shutdown(1.0)
            handler = value.coordinator._active_handler
            assert handler is not None
            handler.close_storage()


@pytest.mark.parametrize("kind", ["notice", "submit"])
@pytest.mark.parametrize("restart", [False, True], ids=["same-generation", "reassociated"])
def test_settled_receipt_survives_pressure_until_worker_reads(bench, monkeypatch, kind, restart):
    entered, resume = Event(), Event()
    original_wait = bench.receipts.wait
    held = []

    def pause_first_read(token, timeout):
        if not entered.is_set():
            held.append(token)
            entered.set()
            assert resume.wait(2.0)
        return original_wait(token, timeout)

    monkeypatch.setattr(bench.receipts, "wait", pause_first_read)
    try:
        bench.submit(kind, 0)
        if restart:
            _restart(bench.coordinator)
        bench.transport.release.set()
        assert entered.wait(1.0)
        _wait_until(lambda: bench.receipts.is_settled(held[0]))
        for index in range(1, bench.receipts._capacity + 1):
            bench.submit(kind, index)
            _wait_until(lambda: bench.worker._pending == 1)
        retained_before_read = bench.receipts.is_settled(held[0])
        resume.set()
        assert bench.coordinator.drain(1.0).complete
        assert Counter(bench.applied(kind)) == {f"m{i}": 1 for i in range(bench.receipts._capacity + 1)}
        assert retained_before_read
        assert bench.coordinator.read_counts().outbox_count == 0
    finally:
        resume.set()


@pytest.mark.parametrize("kind", ["notice", "submit"])
@pytest.mark.parametrize("queued", [False, True], ids=["before-enqueue", "after-settlement"])
def test_tell_exception_releases_claim_without_reapplying(bench, kind, queued):
    attempted = []

    def raise_once(cell, command):
        if not isinstance(command, (DispatchIoCompleted, ReassociateIoCompletion)):
            return None
        completion = command.completion if isinstance(command, ReassociateIoCompletion) else command
        attempted.append(completion.receipt_token)
        if len(attempted) == 1:
            if queued:
                assert ActorCell.tell(cell, command) is AdmissionResult.ACCEPTED
                _wait_until(lambda: bench.receipts.is_settled(completion.receipt_token))
            raise RuntimeError("completion admission failed")
        return None

    bench.host.intercept_tell(raise_once)
    bench.submit(kind, 0)
    if queued:
        _restart(bench.coordinator)
    bench.transport.release.set()
    _wait_until(lambda: bench.worker._pending == 0)
    assert len(attempted) == (1 if queued else 2)
    for index in range(1, bench.receipts._capacity + 1):
        bench.submit(kind, index)
        _wait_until(lambda: bench.worker._pending == 0)
    assert bench.coordinator.drain(1.0).complete
    assert Counter(bench.applied(kind)) == {f"m{i}": 1 for i in range(bench.receipts._capacity + 1)}
    assert bench.coordinator.read_counts().outbox_count == 0


@pytest.mark.parametrize("bench", [False], indirect=True)
def test_four_replies_reused_across_restart_release_the_lane(bench):
    messages = [
        replace(_message(f"m{i}"), recipient=f"agent:owner:node-{i}:bob", intent="reply", idempotency_key=f"reply:m{i}")
        for i in range(4)
    ]
    results = []

    def submit(facade, message):
        try:
            results.append(facade.submit(message))
        except Exception as exc:
            results.append(exc)

    def submit_all(timeout):
        facade = DeliveryCustodyFacade(bench.coordinator, bench.path, timeout=timeout)
        callers = [Thread(target=submit, args=(facade, message), daemon=True) for message in messages]
        for caller in callers:
            caller.start()
        return callers

    first = submit_all(0.1)
    assert all(bench.transport.entered.acquire(timeout=1.0) for _ in messages)
    _restart(bench.coordinator)
    for caller in first:
        caller.join(1.0)
    assert len(results) == 4 and all(isinstance(result, InboxAuthorityTimeout) for result in results)
    results.clear()
    second = submit_all(2.0)
    _wait_until(lambda: bench.worker._pending == 8)
    bench.transport.release.set()
    for caller in second:
        caller.join(2.0)
    assert len(results) == 4 and all(result.accepted for result in results)
    assert bench.coordinator.submit(SubmitMessageCommand("free", _message("free"))) is PortAdmission.ACCEPTED
    assert bench.coordinator.drain(1.0).complete
    assert bench.coordinator.read_counts().outbox_count == 0
    assert Counter(bench.transport.deliveries) == {**{message.message_id: 2 for message in messages}, "free": 1}
    assert Counter(bench.applied("submit")) == {**{message.message_id: 1 for message in messages}, "free": 1}
    requests = bench.requests()
    applied = {event.receipt_token for event in bench.events.snapshot() if isinstance(event, DispatchIoCompleted)}
    assert {request.receipt_token for request in requests if request.generation == 2} == applied


@pytest.mark.parametrize("kind", [DispatchIoKind.NOTICE, DispatchIoKind.DELIVERY])
def test_unknown_reassociated_kind_settles(bench, monkeypatch, caplog, kind):
    def unknown(request):
        return submit(replace(request, kind=kind, completion_kind="forgotten"))

    submit = bench.worker.submit
    monkeypatch.setattr(bench.worker, "submit", unknown)
    bench.submit("notice", 0)
    _restart(bench.coordinator)
    bench.transport.release.set()
    assert bench.coordinator.drain(1.0).complete
    token = bench.requests()[0].receipt_token
    assert bench.receipts.is_settled(token)
    assert len([record for record in caplog.records if record.levelname == "ERROR" and "forgotten" in record.message]) == 1
    assert bench.applied("notice") == []


def test_receipt_table_full_retries_without_losing_completion(bench):
    for index in range(bench.receipts._capacity):
        assert bench.receipts.claim(f"held-{index}", 1) is CompletionReceiptClaim.NEW
    bench.transport.release.set()
    bench.submit("notice", 0)
    _wait_until(lambda: bench.worker._lane.snapshot().completion_retries > 0)
    assert bench.applied("notice") == []
    bench.receipts.acknowledge("held-0", CompletionReceiptState.SETTLED)
    assert bench.receipts.wait("held-0", 0) is CompletionReceiptState.SETTLED
    assert bench.coordinator.drain(1.0).complete
    assert bench.applied("notice") == ["m0"]


@pytest.mark.parametrize("failed", [False, True])
def test_same_generation_completion_with_no_pending_claim_settles(bench, caplog, failed):
    bench.transport.release.set()
    for index in range(bench.receipts._capacity + 1):
        bench.submit("notice", index)
        _wait_until(lambda: bench.worker._pending == 0)
    request = bench.requests()[0]
    assert not bench.receipts.is_settled(request.receipt_token)
    completion = next(event for event in bench.events.snapshot() if isinstance(event, DispatchIoCompleted))
    if failed:
        completion = DispatchIoFailed(
            request.correlation_id, request.generation, request.version, "INJECTED", "retired request", request.receipt_token,
        )
    assert bench.coordinator._on_io_completion(request, completion) is AdmissionResult.ACCEPTED
    assert Counter(bench.applied("notice")) == {f"m{i}": 1 for i in range(bench.receipts._capacity + 1)}
    assert len([record for record in caplog.records if record.levelname == "WARNING" and request.correlation_id in record.message]) == 1
    assert bench.coordinator.drain(1.0).complete


@pytest.mark.parametrize("handoff", [False, True], ids=["reassociation", "durable-handoff"])
def test_older_notice_token_leaves_newer_pending(bench, monkeypatch, handoff):
    from mobe.core.domain.messaging.inbox.actor.custody import DeliveryCustody

    request_io = DeliveryCustody._request_io

    def reuse_correlation(handler, request, **options):
        request_io(handler, replace(request, correlation_id="reused"), **options)

    monkeypatch.setattr(DeliveryCustody, "_request_io", reuse_correlation)
    bench.submit("notice", 0)
    _restart(bench.coordinator)
    assert bench.coordinator.submit(ReceiveMessageCommand("new", _refused("m1", 0))) is PortAdmission.ACCEPTED
    _wait_until(lambda: bench.worker._pending == 2)
    old, new = bench.requests()
    assert old.receipt_token != new.receipt_token
    if handoff:
        assert bench.receipts.claim(old.receipt_token, old.generation) is CompletionReceiptClaim.NEW
        assert bench.coordinator._handoffs.record(old.correlation_id, old.receipt_token)
    bench.transport.release.set()
    assert bench.coordinator.drain(1.0).complete
    assert bench.applied("notice") == ["m1"]
    assert [event.receipt_token for event in bench.events.snapshot() if isinstance(event, DispatchIoCompleted)] == [new.receipt_token]


def test_old_token_does_not_consume_a_same_generation_request(bench, caplog):
    bench.submit("notice", 0)
    [current] = bench.requests()
    old = replace(current, receipt_token="old-token")
    completion = DispatchIoFailed(old.correlation_id, old.generation, old.version, "INJECTED", "older result", old.receipt_token)
    assert bench.coordinator._on_io_completion(old, completion) is AdmissionResult.ACCEPTED
    assert bench.applied("notice") == []
    assert len([record for record in caplog.records if record.levelname == "WARNING" and current.correlation_id in record.message]) == 1
    bench.transport.release.set()
    assert bench.coordinator.drain(1.0).complete
    assert bench.applied("notice") == ["m0"]
    assert [event.receipt_token for event in bench.events.snapshot() if isinstance(event, DispatchIoCompleted)] == [current.receipt_token]


def test_restart_pending_keeps_notice_until_reassociation(bench):
    bench.submit("notice", 0)
    _restart(bench.coordinator)
    bench.host.intercept_snapshot(lambda _cell, snapshot: replace(snapshot, state=ActorState.RESTART_PENDING))
    try:
        bench.transport.release.set()
        _wait_until(lambda: bench.worker._lane.snapshot().completion_retries > 0)
        assert bench.applied("notice") == []
    finally:
        bench.host.intercept_snapshot(None)
    assert bench.coordinator.drain(1.0).complete
    assert bench.applied("notice") == ["m0"]


def test_reassociation_retries_after_another_restart(bench):
    generations = []
    entered, resume = Event(), Event()

    def pause_first_reassociation(_cell, command):
        if isinstance(command, ReassociateIoCompletion):
            generations.append(command.generation)
            if command.generation == 2:
                entered.set()
                assert resume.wait(2.0)
        return None

    bench.host.intercept_tell(pause_first_reassociation)
    bench.submit("notice", 0)
    _restart(bench.coordinator)
    try:
        bench.transport.release.set()
        assert entered.wait(1.0)
        _restart(bench.coordinator)
        assert bench.applied("notice") == []
    finally:
        resume.set()
    assert bench.coordinator.drain(1.0).complete
    assert generations == [2, 3]
    assert bench.applied("notice") == ["m0"]


def test_quarantined_notice_applies_once_after_reset(bench):
    bench.submit("notice", 0)
    cell = bench.coordinator._cell
    for generation in range(2, 5):
        assert cell.tell(object()) is AdmissionResult.ACCEPTED
        _wait_until(lambda: cell.snapshot().generation == generation and cell.snapshot().state is ActorState.RUNNING)
    assert cell.tell(object()) is AdmissionResult.ACCEPTED
    _wait_until(lambda: cell.snapshot().state is ActorState.QUARANTINED)
    bench.transport.release.set()
    _wait_until(lambda: bench.worker._lane.snapshot().completion_retries > 0)
    assert bench.applied("notice") == []
    assert cell.reset()
    _wait_until(lambda: bench.worker._pending == 0)
    assert bench.coordinator.drain(1.0).complete
    assert bench.applied("notice") == ["m0"]
