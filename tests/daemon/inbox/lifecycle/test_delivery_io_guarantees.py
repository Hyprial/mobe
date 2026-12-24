"""What delivery I/O promises about order, retained results and closing (#1657)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.alarm import Alarm
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.actor import (
    DeliveryCustodyCoordinator,
    DeliveryIoWorker,
    DispatchIoFailed,
    DispatchIoKind,
    DispatchIoRequested,
    DispatchItem,
)
from mobe.core.engine import AdmissionResult

_WATCHDOG_SECONDS = 10.0
_THREADS = "mobe-delivery-io"


def eventually(predicate):
    deadline = time.monotonic() + _WATCHDOG_SECONDS
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.002)


def delivery(identity, *recipients):
    items = tuple(
        DispatchItem(InboxMessage(
            message_id=f"{identity}:{recipient}",
            conversation_id="c",
            sender="sender",
            recipient=recipient,
            payload=b"body",
            intent="request",
            lifecycle=DeliveryLifecycle.ONLINE_ONLY,
            idempotency_key=f"{identity}:{recipient}",
            created_at_ms=1,
        ))
        for recipient in recipients
    )
    return DispatchIoRequested(
        identity, 1, 1, DispatchIoKind.DELIVERY, items=items, receipt_token=f"receipt-{identity}"
    )


def alarm_from(identity, sender):
    alarm = Alarm(
        correlation_id=identity, message_id=identity, conversation_id="c",
        sender=sender, recipient="operator", reason="TEST", audience="human",
    )
    return DispatchIoRequested(identity, 1, 1, DispatchIoKind.ALARM, alarm=alarm)


class Bench:
    """One worker with a transport, a result sink and a handoff under test control."""

    def __init__(self, actor_host):
        self.effects, self.offers, self.handoffs = [], [], []
        self.accepted, self.log = [], []
        self.held = {}
        self.accepting = True
        self.handoff_accepts = False
        self.fail = {}
        self.sink_fault = None
        self.sink_delay = 0.0
        before = set(threading.enumerate())
        self.worker = DeliveryIoWorker(
            SimpleNamespace(is_online=lambda _recipient: True, deliver=self._deliver),
            self._complete,
            self._hand_off,
            actor_host=actor_host,
            capacity=32,
            alarm_human_delivery=lambda alarm, _text: self._effect(alarm.message_id),
            completion_deadline=0.05,
            completion_backoff=(0.005,),
        )
        self.threads = [
            thread for thread in threading.enumerate()
            if thread not in before and thread.name.startswith(_THREADS)
        ]

    def hold(self, effect):
        self.held[effect] = threading.Event()
        return self.held[effect]

    def _deliver(self, message):
        return self._effect(message.message_id)

    def _effect(self, identity):
        self.effects.append(identity)
        self.log.append(("effect", identity))
        if identity in self.held:
            assert self.held[identity].wait(_WATCHDOG_SECONDS)
        if identity in self.fail:
            raise self.fail.pop(identity)
        return True

    def _complete(self, request, completion):
        self.offers.append((request.correlation_id, completion))
        if self.sink_fault is not None:
            fault, self.sink_fault = self.sink_fault, None
            raise fault
        if self.accepting:
            self.accepted.append((request.correlation_id, completion))
            self.log.append(("accepted", request.correlation_id))
            return AdmissionResult.ACCEPTED
        time.sleep(self.sink_delay)
        return AdmissionResult.CLOSED

    def _hand_off(self, request, _completion, reason):
        self.handoffs.append((request.correlation_id, reason))
        return self.handoff_accepts

    def offered(self, identity):
        return sum(correlation == identity for correlation, _completion in self.offers)

    def assert_original_accepted_once_before(self, identity, later_effect):
        """The first result itself is accepted, and only then the next effect runs."""

        original = next(result for name, result in self.offers if name == identity)
        accepted = [result for name, result in self.accepted if name == identity]
        assert len(accepted) == 1 and accepted[0] is original
        assert original.receipt_token == f"receipt-{identity}"
        assert self.log.index(("accepted", identity)) < self.log.index(("effect", later_effect))

    def running(self):
        return [thread for thread in self.threads if thread.is_alive()]


@pytest.fixture
def waits(monkeypatch):
    """Timeout of every condition wait, by thread name."""

    seen = {}
    original = threading.Condition.wait

    def wait(self, timeout=None):
        seen.setdefault(threading.current_thread().name, []).append(timeout)
        return original(self, timeout)

    monkeypatch.setattr(threading.Condition, "wait", wait)
    return seen


@pytest.fixture
def bench(waits, actor_host):
    bench = Bench(actor_host)
    assert len(bench.threads) == 4
    yield bench
    for event in bench.held.values():
        event.set()
    bench.accepting = True
    assert bench.worker.drain(_WATCHDOG_SECONDS)
    assert not bench.running()


def test_a_request_blocked_on_one_recipient_keeps_its_place_for_the_others(bench):
    release = bench.hold("first:a")
    assert bench.worker.submit(delivery("first", "a"))
    eventually(lambda: bench.effects == ["first:a"])
    assert bench.worker.submit(delivery("batch", "a", "b"))
    assert bench.worker.submit(delivery("later", "b"))
    assert bench.worker.submit(delivery("free", "c"))
    eventually(lambda: bench.offered("free") == 1)
    assert bench.effects == ["first:a", "free:c"]
    release.set()
    eventually(lambda: bench.offered("later") == 1)
    assert bench.effects == ["first:a", "free:c", "batch:a", "batch:b", "later:b"]


def test_an_alarm_takes_its_senders_place_in_the_order(bench):
    release = bench.hold("alarm")
    assert bench.worker.submit(alarm_from("alarm", "a"))
    eventually(lambda: bench.effects == ["alarm"])
    assert bench.worker.submit(delivery("later", "a"))
    assert bench.worker.submit(delivery("free", "c"))
    eventually(lambda: bench.offered("free") == 1)
    assert bench.effects == ["alarm", "free:c"]
    release.set()
    eventually(lambda: bench.effects[-1] == "later:a")


def test_a_recipient_stays_blocked_until_its_result_is_settled(bench):
    bench.accepting = False
    assert bench.worker.submit(delivery("first", "a"))
    eventually(lambda: bench.offered("first") >= 2)
    assert bench.worker.submit(delivery("later", "a"))
    assert bench.worker.submit(delivery("free", "c"))
    eventually(lambda: bench.offered("free") >= 2)
    assert bench.effects == ["first:a", "free:c"]
    bench.accepting = True
    eventually(lambda: bench.offered("later") == 1)
    assert bench.effects == ["first:a", "free:c", "later:a"]


def test_a_retained_result_is_offered_again_without_another_handoff(bench):
    bench.accepting = False
    assert bench.worker.submit(delivery("first", "a"))
    eventually(lambda: bench.offered("first") >= 4)
    assert bench.handoffs == [("first", "state-actor-closed")]
    bench.accepting = True


def test_a_result_and_handoff_refused_once_still_settle_without_a_new_request(bench):
    bench.accepting = False
    assert bench.worker.submit(delivery("first", "a"))
    assert bench.worker.submit(delivery("later", "a"))
    eventually(lambda: len(bench.handoffs) == 1)
    bench.accepting = True
    eventually(lambda: bench.offered("later") == 1)
    assert bench.effects == ["first:a", "later:a"]
    bench.assert_original_accepted_once_before("first", "later:a")


def test_a_fault_while_settling_keeps_the_result_and_the_worker(bench):
    bench.sink_fault = SystemExit("settling stopped")
    assert bench.worker.submit(delivery("first", "a"))
    eventually(lambda: bench.offered("first") == 2)
    assert bench.worker.submit(delivery("later", "a"))
    eventually(lambda: bench.offered("later") == 1)
    assert bench.effects == ["first:a", "later:a"]
    bench.assert_original_accepted_once_before("first", "later:a")
    assert len(bench.running()) == 4


def test_an_effect_that_stops_its_thread_fails_and_leaves_the_worker(bench):
    bench.fail["first:a"] = SystemExit("effect stopped")
    assert bench.worker.submit(delivery("first", "a"))
    assert bench.worker.submit(delivery("later", "a"))
    eventually(lambda: bench.offered("later") == 1)
    failed = bench.offers[0][1]
    assert isinstance(failed, DispatchIoFailed)
    assert (failed.code, failed.detail) == ("DISPATCH_IO_FAILED", "SystemExit")
    assert len(bench.running()) == 4


def test_nothing_is_accepted_once_a_drain_has_started(bench):
    release = bench.hold("first:a")
    assert bench.worker.submit(delivery("first", "a"))
    assert not bench.worker.drain(0.01)
    assert not bench.worker.submit(delivery("late", "b"))
    release.set()
    assert bench.worker.drain(_WATCHDOG_SECONDS)
    assert bench.effects == ["first:a"]


def test_a_drain_offers_the_handoff_again(bench):
    bench.accepting = False
    assert bench.worker.submit(delivery("first", "a"))
    eventually(lambda: bench.offered("first") >= 2)
    bench.handoff_accepts = True
    assert bench.worker.drain(_WATCHDOG_SECONDS)
    assert bench.handoffs == [
        ("first", "state-actor-closed"), ("first", "drain-handoff-recheck"),
    ]


def test_workers_end_by_themselves_after_a_drain_that_ran_out_of_time(bench):
    release = bench.hold("first:a")
    assert bench.worker.submit(delivery("first", "a"))
    assert bench.worker.submit(delivery("later", "a"))
    assert not bench.worker.drain(0.01)
    release.set()
    eventually(lambda: not bench.running())
    assert bench.effects == ["first:a", "later:a"]


def test_idle_workers_wait_without_a_timeout(bench, waits):
    names = [thread.name for thread in bench.threads]
    eventually(lambda: all(waits.get(name) for name in names))
    assert {timeout for name in names for timeout in waits[name]} == {None}
    assert bench.worker.submit(delivery("first", "a"))
    eventually(lambda: bench.offered("first") == 1)
    eventually(lambda: all(waits[name][-1] is None for name in names))


def test_a_drain_keeps_its_limit_while_results_are_refused_slowly(bench):
    bench.accepting = False
    for index in range(4):
        assert bench.worker.submit(delivery(f"r{index}", f"recipient-{index}"))
    eventually(lambda: all(bench.offered(f"r{index}") >= 2 for index in range(4)))
    bench.sink_delay = 0.3
    started = time.monotonic()
    assert not bench.worker.drain(0.05)
    assert time.monotonic() - started < 0.3
    bench.sink_delay = 0.0


def test_four_retained_results_hold_other_recipients_until_accepted(bench):
    bench.accepting = False
    for index in range(4):
        assert bench.worker.submit(delivery(f"r{index}", f"recipient-{index}"))
    eventually(lambda: all(bench.offered(f"r{index}") >= 2 for index in range(4)))
    assert bench.worker.submit(delivery("later", "other"))
    seen = len(bench.offers)
    eventually(lambda: len(bench.offers) >= seen + 8)
    assert "later:other" not in bench.effects
    bench.accepting = True
    eventually(lambda: bench.offered("later") == 1)


def test_a_failed_actor_start_keeps_its_error_and_leaves_no_worker(tmp_path, actor_host):
    class Host:
        def __getattr__(self, name):
            return getattr(actor_host, name)

        def spawn(self, _spec):
            raise RuntimeError("actor start failed")

    def workers():
        return sum(thread.name.startswith(_THREADS) for thread in threading.enumerate())

    before = workers()
    with pytest.raises(RuntimeError, match="actor start failed"):
        DeliveryCustodyCoordinator(
            tmp_path / "inbox.sqlite3", SimpleNamespace(), SimpleNamespace(), actor_host=Host()
        )
    assert workers() == before
