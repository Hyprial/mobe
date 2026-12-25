"""Tests for #1934: capped backoff, reopen wake-up, and notice coalescing.

Decision record (file header; no inline comments by repository rule):
- Every test uses a fake native transport double, a controlled
  ``GenerationScheduler`` timer factory, and an offset monotonic clock so the
  full 1, 2, 4, 5, 5 s schedule is verified with zero real long waits.
- The offset clock delegates to real ``time.monotonic`` plus a manually
  advanced offset so real wall-clock drain/close deadlines continue to behave
  normally whenever the offset is stationary.
- A wait does not charge the time the whole process stood still (#2866): a
  collection of the test process can hold the interpreter longer than the
  2 s limit. A lost retry still fails after 2 s of running time, and the
  failure prints the timers, the lanes and every thread's stack.
- No ``zenoh`` imports, no ``ZenohConfig``, no ``ZenohTransport``.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.edge.adapters.transport.transport.api import TransportSample
from mobe.core.edge.adapters.transport.transport.session_actor import (
    RecoverCallbacks,
    TransportSessionAuthority,
)
from mobe.core.engine.scheduler import GenerationScheduler
from mobe.kernel import AdmissionResult
from tests.support.frozen_waits import wait_unfrozen

REAL_MONOTONIC = time.monotonic
_SUBJECT: dict[str, object] = {}


def _wait_until(predicate, *, timeout: float = 2.0, description: str = "condition") -> None:
    wait_unfrozen(predicate, timeout=timeout, description=description, state=_SUBJECT.get("state"))


def _describe(owner: TransportSessionAuthority, controlled: ControlledScheduler, native: DegradedNative) -> str:
    timers = [(t.key, t.delay, "fired" if t.fired else "cancelled" if t.cancelled else "pending") for t in controlled.timers]
    lanes = {name: getattr(owner, name).snapshot() for name in ("_control", "_data", "_send")}
    active = [type(command.payload).__name__ for command in owner._active.values()]
    return (
        f"declare_calls={native.declare_calls} native={native.state} timers={timers} "
        f"notice_queued={owner._recovery_queued} refresh_failures={owner._refresh_failures} "
        f"active={active} deferred={len(owner._deferred)} lanes={lanes}"
    )


class OffsetClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._offset = 0.0

    def now(self) -> float:
        with self._lock:
            return REAL_MONOTONIC() + self._offset

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._offset += seconds


class FakeTimer:
    def __init__(self, delay: float, function, args=()) -> None:
        self.delay = delay
        self.key = args[0] if args else None
        self._function = function
        self._args = args
        self.daemon = True
        self.started = False
        self.cancelled = False
        self.fired = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if self.cancelled or self.fired:
            return
        self.fired = True
        self._function(*self._args)


class ControlledScheduler:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.timers: list[FakeTimer] = []
        self.scheduler = GenerationScheduler(timer_factory=self._make_timer)

    def _make_timer(self, delay: float, function, args=()) -> FakeTimer:
        timer = FakeTimer(delay, function, args=args)
        with self._lock:
            self.timers.append(timer)
        return timer

    def pending_timers(self, *, key: str | None = None) -> list[FakeTimer]:
        with self._lock:
            return [
                t
                for t in self.timers
                if t.started
                and not t.cancelled
                and not t.fired
                and (key is None or t.key == key)
            ]

    def delays(self) -> list[float]:
        with self._lock:
            return [t.delay for t in self.timers]

    def fire_pending(
        self, clock: OffsetClock, *, key: str | None = None, advance: bool = True
    ) -> float:
        pending = self.pending_timers(key=key)
        assert len(pending) == 1, f"expected 1 pending timer (key={key!r}), found {len(pending)}"
        timer = pending[0]
        if advance and timer.delay > 0:
            clock.advance(timer.delay)
        timer.fire()
        return timer.delay

    def shutdown(self, timeout: float = 5.0) -> bool:
        return self.scheduler.shutdown(timeout)


@dataclass
class FakeRegistration:
    closed: bool = False

    def close(self) -> None:
        self.closed = True


class DegradedNative:
    def __init__(self, *, support_on_rebuild: bool = True) -> None:
        self.config = SimpleNamespace(connect=())
        self.state = "open"
        self.fail_reconfigure = False
        self.fail_declare = False
        self.declare_calls = 0
        self.overflow_count = 0
        self.hooks: list = []
        self.native_calls_during_hook = 0
        self._in_hook = False
        self._lock = threading.Lock()
        if not support_on_rebuild:
            self.on_rebuild = None

    def on_rebuild(self, hook):
        with self._lock:
            self.hooks.append(hook)

        def remove() -> None:
            with self._lock:
                if hook in self.hooks:
                    self.hooks.remove(hook)

        return remove

    def trigger_rebuild(self) -> None:
        with self._lock:
            hooks = list(self.hooks)
        self._in_hook = True
        try:
            for hook in hooks:
                hook()
        finally:
            self._in_hook = False

    def _record_call(self) -> None:
        if self._in_hook:
            self.native_calls_during_hook += 1

    def subscribe(self, key, callback):
        self._record_call()
        with self._lock:
            self.declare_calls += 1
            should_fail = self.fail_declare
        if should_fail:
            raise RuntimeError("session degraded")
        return FakeRegistration()

    def validate_endpoints(self, endpoints):
        pass

    def drain_queries(self):
        pass

    def resume_queries(self):
        pass

    def reconfigure_connect(self, endpoints):
        self._record_call()
        if self.fail_reconfigure:
            self.state = "degraded"
            self.fail_declare = True
            raise RuntimeError("session rebuild failed")
        self.config = SimpleNamespace(connect=endpoints)

    def query(self, key, payload, *, timeout=3.0, errors=None, all_replies=False):
        self._record_call()
        return [TransportSample(key, payload)]

    def session_health(self):
        self._record_call()
        return {"state": self.state}

    def callback_overflow_count(self) -> int:
        self._record_call()
        return self.overflow_count

    def close(self) -> None:
        self._record_call()
        self.state = "closed"


def _make_authority(monkeypatch, native: DegradedNative):
    clock = OffsetClock()
    monkeypatch.setattr(time, "monotonic", clock.now)
    controlled = ControlledScheduler()
    owner = TransportSessionAuthority(
        native,
        actor_host_fallback=standalone_actor_host_registry,
        scheduler=controlled.scheduler,
    )
    monkeypatch.setitem(_SUBJECT, "state", lambda: _describe(owner, controlled, native))
    return owner, controlled, clock


def _trigger_degraded_reconfigure(owner: TransportSessionAuthority, native: DegradedNative) -> None:
    owner.subscribe("mobe/v1/org/fs/announce/loop", lambda _sample: None)
    native.fail_reconfigure = True
    with pytest.raises(RuntimeError, match="session rebuild failed"):
        owner.reconfigure_connect(("tcp/127.0.0.1:1",))


def test_idle_degraded_refresh_uses_capped_exponential_backoff(monkeypatch) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="initial 1s backoff timer",
        )
        time.sleep(0.05)
        assert native.declare_calls == 2

        observed_delays = []
        for expected_calls in range(3, 8):
            delay = controlled.fire_pending(clock)
            observed_delays.append(delay)
            _wait_until(
                lambda target=expected_calls: native.declare_calls == target
                and len(controlled.pending_timers()) == 1,
                description=f"backoff refresh attempt {expected_calls}",
            )
            time.sleep(0.02)
            assert native.declare_calls == expected_calls

        assert observed_delays == [1.0, 2.0, 4.0, 5.0, 5.0]
    finally:
        owner.close()
        controlled.shutdown()


def test_degraded_backoff_holds_with_a_query_in_flight(monkeypatch) -> None:
    native = DegradedNative()
    entered, release = threading.Event(), threading.Event()
    original_query = native.query

    def slow_query(key, payload, *, timeout=3.0, errors=None, all_replies=False):
        if payload == b"blocked":
            entered.set()
            assert release.wait(3.0)
        return original_query(
            key, payload, timeout=timeout, errors=errors, all_replies=all_replies
        )

    native.query = slow_query
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="initial backoff timer",
        )
        assert controlled.pending_timers()[0].delay == 1.0
        assert native.declare_calls == 2

        query_error: list[BaseException] = []

        def run_blocked_query() -> None:
            try:
                owner.query("mobe/v1/feed-read/dev", b"blocked", timeout=2.0)
            except BaseException as exc:
                query_error.append(exc)

        worker = threading.Thread(target=run_blocked_query)
        worker.start()
        assert entered.wait(2.0)

        assert controlled.fire_pending(clock) == 1.0
        time.sleep(0.05)
        assert native.declare_calls == 2

        release.set()
        worker.join(timeout=2.0)
        assert not query_error

        _wait_until(
            lambda: native.declare_calls == 3 and len(controlled.pending_timers()) == 1,
            description="deferred refresh after blocked query",
        )
        assert controlled.pending_timers()[0].delay == 2.0

        owner.query("mobe/v1/feed-read/dev", b"fast", timeout=2.0)
        time.sleep(0.05)
        assert native.declare_calls == 3
        assert len(controlled.pending_timers()) == 1
        assert controlled.pending_timers()[0].delay == 2.0

        assert controlled.fire_pending(clock) == 2.0
        _wait_until(
            lambda: native.declare_calls == 4 and len(controlled.pending_timers()) == 1,
            description="second backoff refresh",
        )
        assert controlled.pending_timers()[0].delay == 4.0
    finally:
        release.set()
        owner.close()
        controlled.shutdown()


def test_native_reopen_refreshes_immediately_and_resets_backoff_to_one(monkeypatch) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="1s timer",
        )
        assert controlled.fire_pending(clock) == 1.0
        _wait_until(
            lambda: native.declare_calls == 3 and len(controlled.pending_timers()) == 1,
            description="2s timer",
        )
        assert controlled.fire_pending(clock) == 2.0
        _wait_until(
            lambda: native.declare_calls == 4 and len(controlled.pending_timers()) == 1,
            description="4s timer",
        )
        assert controlled.pending_timers()[0].delay == 4.0

        native.state = "open"
        native.fail_declare = False
        native.trigger_rebuild()

        _wait_until(
            lambda: len(controlled.pending_timers(key="callback-history-reopen")) == 1
            and controlled.pending_timers(key="callback-history-reopen")[0].delay == 0.0,
            description="immediate 0s reopen wake-up timer",
        )
        assert controlled.fire_pending(clock, key="callback-history-reopen", advance=False) == 0.0
        _wait_until(
            lambda: owner.projection().callbacks_complete,
            description="callbacks complete after reopen refresh",
        )
        assert native.declare_calls == 5

        native.fail_reconfigure = True
        with pytest.raises(RuntimeError, match="session rebuild failed"):
            owner.reconfigure_connect(("tcp/127.0.0.1:2",))
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="reset backoff timer after new failure",
        )
        assert controlled.pending_timers()[0].delay == 1.0
    finally:
        owner.close()
        controlled.shutdown()


def test_failure_during_reopen_refresh_restarts_backoff_at_one(monkeypatch) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        for expected_delay, expected_calls in ((1.0, 3), (2.0, 4), (4.0, 5)):
            _wait_until(
                lambda: len(controlled.pending_timers()) == 1,
                description=f"{expected_delay}s timer",
            )
            assert controlled.fire_pending(clock) == expected_delay
            _wait_until(
                lambda target=expected_calls: native.declare_calls == target,
                description=f"declare call {expected_calls}",
            )
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1
            and controlled.pending_timers()[0].delay == 5.0,
            description="5s capped timer before reopen",
        )

        native.trigger_rebuild()
        _wait_until(
            lambda: len(controlled.pending_timers(key="callback-history-reopen")) == 1
            and controlled.pending_timers(key="callback-history-reopen")[0].delay == 0.0,
            description="0s reopen timer",
        )
        assert controlled.fire_pending(clock, key="callback-history-reopen", advance=False) == 0.0
        _wait_until(
            lambda: native.declare_calls == 6 and len(controlled.pending_timers()) == 1,
            description="failed reopen refresh reschedules at 1s",
        )
        assert controlled.pending_timers()[0].delay == 1.0

        assert controlled.fire_pending(clock) == 1.0
        _wait_until(
            lambda: native.declare_calls == 7 and len(controlled.pending_timers()) == 1,
            description="second attempt after reopen failure uses 2s",
        )
        assert controlled.pending_timers()[0].delay == 2.0
    finally:
        owner.close()
        controlled.shutdown()


def test_close_during_backoff_cancels_timer_unhooks_native_and_stops_refreshes(
    monkeypatch,
) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="pending backoff timer",
        )
        pending_timer = controlled.pending_timers()[0]
        assert len(native.hooks) == 1

        started = REAL_MONOTONIC()
        owner.close()
        elapsed = REAL_MONOTONIC() - started

        assert elapsed < 1.0
        assert owner.projection().closed is True
        assert pending_timer.cancelled is True
        assert controlled.pending_timers() == []
        assert native.hooks == []

        calls_at_close = native.declare_calls
        clock.advance(60.0)
        pending_timer.fire()
        time.sleep(0.05)
        assert native.declare_calls == calls_at_close
    finally:
        controlled.shutdown()


def test_many_concurrent_recovery_triggers_enqueue_at_most_one_notice(monkeypatch) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    cell_type = type(owner._cell)
    original_tell = cell_type.tell
    notice_count = 0
    count_lock = threading.Lock()
    entered_actor = threading.Event()
    release_actor = threading.Event()
    original_pump = owner._pump
    hold_next_turn = threading.Event()

    def wrapped_tell(cell, command):
        nonlocal notice_count
        if cell is owner._cell and isinstance(command, RecoverCallbacks):
            with count_lock:
                notice_count += 1
        return original_tell(cell, command)

    def gated_pump():
        if hold_next_turn.is_set():
            hold_next_turn.clear()
            entered_actor.set()
            assert release_actor.wait(3.0)
        return original_pump()

    monkeypatch.setattr(cell_type, "tell", wrapped_tell)
    monkeypatch.setattr(owner, "_pump", gated_pump)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="initial timer",
        )
        hold_next_turn.set()
        blocker = threading.Thread(
            target=lambda: owner.query("mobe/v1/feed-read/dev", b"hold", timeout=2.0)
        )
        blocker.start()
        assert entered_actor.wait(2.0)

        controlled.fire_pending(clock)
        for _ in range(5):
            native.trigger_rebuild()
            for timer in controlled.pending_timers():
                timer.fire()
        native.state = "open"
        native.fail_declare = False
        for bump in range(1, 5):
            native.overflow_count = bump
            owner.projection()
            for timer in controlled.pending_timers():
                timer.fire()

        with count_lock:
            assert notice_count == 1
        assert owner._recovery_queued is True

        release_actor.set()
        blocker.join(timeout=2.0)
        _wait_until(
            lambda: owner.projection().callbacks_complete and not owner._recovery_queued,
            description="callbacks recover and notice flag clears after burst",
        )
    finally:
        release_actor.set()
        owner.close()
        controlled.shutdown()


def test_native_rebuild_hook_does_not_deadlock_while_guard_is_held(monkeypatch) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="initial timer",
        )
        native.state = "open"
        native.fail_declare = False
        hook_done = threading.Event()
        hook_error: list[BaseException] = []

        def fire_hook() -> None:
            try:
                native.trigger_rebuild()
            except BaseException as exc:
                hook_error.append(exc)
            finally:
                hook_done.set()

        with owner._guard:
            thread = threading.Thread(target=fire_hook)
            thread.start()
            assert hook_done.wait(1.0), "native rebuild hook blocked while _guard was held"
            thread.join(timeout=1.0)

        assert not hook_error
        assert native.native_calls_during_hook == 0
        _wait_until(
            lambda: len(controlled.pending_timers(key="callback-history-reopen")) == 1
            and controlled.pending_timers(key="callback-history-reopen")[0].delay == 0.0,
            description="0s timer scheduled by hook",
        )
        assert controlled.fire_pending(clock, key="callback-history-reopen", advance=False) == 0.0
        _wait_until(
            lambda: owner.projection().callbacks_complete,
            description="callbacks recover after guard released",
        )
    finally:
        owner.close()
        controlled.shutdown()


def test_native_without_on_rebuild_still_recovers_via_backoff_timer(monkeypatch) -> None:
    native = DegradedNative(support_on_rebuild=False)
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1
            and controlled.pending_timers()[0].delay == 1.0,
            description="1s timer without on_rebuild",
        )
        native.state = "open"
        native.fail_declare = False
        assert controlled.fire_pending(clock) == 1.0
        _wait_until(
            lambda: owner.projection().callbacks_complete,
            description="callbacks recover via timer without on_rebuild",
        )
    finally:
        owner.close()
        controlled.shutdown()


def test_full_mailbox_refusal_rearms_recovery_timer_and_recovers_after_drain(
    monkeypatch,
) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    cell_type = type(owner._cell)
    original_tell = cell_type.tell
    refuse_once = threading.Event()
    refused = threading.Event()

    def overloaded_tell(cell, command):
        if cell is owner._cell and isinstance(command, RecoverCallbacks) and refuse_once.is_set():
            refuse_once.clear()
            refused.set()
            return AdmissionResult.OVERLOADED
        return original_tell(cell, command)

    monkeypatch.setattr(cell_type, "tell", overloaded_tell)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1
            and controlled.pending_timers()[0].delay == 1.0,
            description="initial 1s timer",
        )

        refuse_once.set()
        assert controlled.fire_pending(clock) == 1.0
        assert refused.is_set()
        assert owner._recovery_queued is False
        _wait_until(
            lambda: len(controlled.pending_timers()) == 1,
            description="re-armed timer after full mailbox refusal",
        )

        native.state = "open"
        native.fail_declare = False
        controlled.fire_pending(clock)
        _wait_until(
            lambda: owner.projection().callbacks_complete,
            description="callbacks recover after mailbox drains",
        )
    finally:
        owner.close()
        controlled.shutdown()


def test_failed_reopen_timer_rearm_leaves_refresh_due_for_later_command(monkeypatch, caplog) -> None:
    native = DegradedNative()
    owner, controlled, clock = _make_authority(monkeypatch, native)
    cell_type = type(owner._cell)
    original_tell = cell_type.tell
    refused = threading.Event()
    refreshed = threading.Event()
    original_factory = controlled._make_timer
    key = "callback-history-reopen"

    def overloaded_tell(cell, command):
        if cell is owner._cell and isinstance(command, RecoverCallbacks) and not refused.is_set():
            refused.set()
            return AdmissionResult.OVERLOADED
        return original_tell(cell, command)

    def timer_factory(delay, function, args=()):
        timer = original_factory(delay, function, args)
        if timer.key == key and delay > 0:
            def fail_start():
                raise RuntimeError("can't start new thread")

            timer.start = fail_start
        return timer

    monkeypatch.setattr(cell_type, "tell", overloaded_tell)
    monkeypatch.setattr(controlled.scheduler, "_timer_factory", timer_factory)
    try:
        owner.on_rebuild_complete(refreshed.set)
        _trigger_degraded_reconfigure(owner, native)
        owner._cell.ask(RecoverCallbacks(), timeout=2)
        assert not owner.projection().callbacks_complete
        assert not refreshed.is_set()
        native.state = "open"
        native.fail_declare = False
        native.trigger_rebuild()
        fired = Future()

        def fire_reopen_timer():
            try:
                fired.set_result(controlled.fire_pending(clock, key=key, advance=False))
            except Exception as error:
                fired.set_exception(error)

        worker = threading.Thread(target=fire_reopen_timer)
        worker.start()
        worker.join(2)
        assert not worker.is_alive()
        assert refused.is_set()
        assert fired.result(0) == 0.0
        failed_timer = controlled.timers[-1]
        assert failed_timer.key == key and failed_timer.delay == 1.0 and failed_timer.cancelled
        assert key not in controlled.scheduler._entries
        assert not owner._recovery_queued
        warnings = [message for message in caplog.messages if "can't start new thread" in message]
        assert len(warnings) == 1 and key in warnings[0]

        clock.advance(2)
        owner.query("later", b"payload")
        assert refreshed.wait(2)
        assert owner.projection().callbacks_complete
        assert not controlled.scheduler._entries
    finally:
        owner.close()
        controlled.shutdown()


@pytest.mark.parametrize("timer_before_failure", [True, False], ids=["timer-before-failure", "timer-after-failure"])
def test_reopen_while_refresh_is_parked_runs_one_immediate_retry_without_clock_advance(
    monkeypatch, timer_before_failure: bool
) -> None:
    native = DegradedNative()
    entered, release = threading.Event(), threading.Event()
    park_next = threading.Event()
    original_subscribe = native.subscribe

    def parking_subscribe(key, callback):
        if park_next.is_set():
            park_next.clear()
            entered.set()
            assert release.wait(3.0)
        return original_subscribe(key, callback)

    native.subscribe = parking_subscribe
    owner, controlled, clock = _make_authority(monkeypatch, native)
    try:
        _trigger_degraded_reconfigure(owner, native)
        _wait_until(
            lambda: len(controlled.pending_timers(key="callback-history")) == 1
            and controlled.pending_timers(key="callback-history")[0].delay == 1.0,
            description="initial 1s backoff timer",
        )
        assert native.declare_calls == 2

        park_next.set()
        assert controlled.fire_pending(clock, key="callback-history") == 1.0
        assert entered.wait(2.0)

        native.trigger_rebuild()
        _wait_until(
            lambda: len(controlled.pending_timers(key="callback-history-reopen")) == 1
            and controlled.pending_timers(key="callback-history-reopen")[0].delay == 0.0,
            description="0s reopen timer while refresh is parked",
        )

        if timer_before_failure:
            assert (
                controlled.fire_pending(
                    clock, key="callback-history-reopen", advance=False
                )
                == 0.0
            )
            _wait_until(
                lambda: not owner._recovery_queued,
                description="actor handled reopen notice while refresh parked",
            )
            release.set()
        else:
            release.set()
            _wait_until(
                lambda: native.declare_calls == 3
                and len(controlled.pending_timers(key="callback-history")) == 1,
                description="parked refresh failed and scheduled backoff",
            )
            assert len(controlled.pending_timers(key="callback-history-reopen")) == 1
            assert (
                controlled.fire_pending(
                    clock, key="callback-history-reopen", advance=False
                )
                == 0.0
            )

        _wait_until(
            lambda: native.declare_calls == 4
            and len(controlled.pending_timers(key="callback-history")) == 1,
            description="one immediate retry without clock advance followed by backoff",
        )
        time.sleep(0.05)
        assert native.declare_calls == 4
        assert controlled.pending_timers(key="callback-history")[0].delay == 1.0
        assert controlled.pending_timers(key="callback-history-reopen") == []
    finally:
        release.set()
        owner.close()
        controlled.shutdown()
