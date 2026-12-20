"""T6, T11, T12: the daemon-stamped seq survives restarts and races.

wp5.md §4.3, §4.5.  Sequence allocation and bus enqueue share one publish
critical section; a full daemon restart clears the high water mark, while a
carrier restart never resets the daemon's counter.

Decisions:
- S9 (layer 4): ``session.register`` and ``session.turn.started``/``ended``
  were removed.  The carrier is now put online as a member
  (``bring_member_online``) and its turn boundaries are published through
  ``TurnObserver.observe_carrier_turn``, the hook the removed IPC
  reports drove and the member turn connector still drives.  The sequence,
  source and reminder assertions are unchanged.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.hooks import TurnObserver
from mobe.core.runtime.ports import HarnessDelivery, HarnessResult, HarnessResultStatus
from mobe.core.app.biz_hooks.reminder import ReplyReminderConsumer
from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage

from tests.support.members import bring_member_online
from tests.daemon.harnesses.carrier.turns.support import (
    A_NAME,
    X_URI,
    _TurnApp,
    _wall_clock,
)

EVENTS = ("turn.started", "turn.completed", "turn.failed")


def _request(turn_app: _TurnApp, message_id: str = "r1") -> None:
    turn_app.inbox.receive(
        InboxMessage(
            message_id=message_id,
            conversation_id="conv-seq",
            sender=X_URI,
            recipient=turn_app.a_uri,
            payload=json.dumps({"message": "please answer"}).encode(),
            intent="request",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1,
        )
    )


def _online(turn_app: _TurnApp) -> None:
    bring_member_online(
        turn_app.app, A_NAME, "session-1", harness="pi", create=False
    )


def _carrier_turn(turn_app: _TurnApp, clock: dict[str, int], advance_ms: int) -> None:
    started_at_ms = clock["now"]
    TurnObserver(turn_app.hooks).observe_carrier_turn(
        turn_id="test-carrier", actor=turn_app.a_uri,
        phase="started",
        at_ms=started_at_ms,
        started_at_ms=started_at_ms,
    )
    clock["now"] = clock["now"] + advance_ms
    TurnObserver(turn_app.hooks).observe_carrier_turn(
        turn_id="test-carrier", actor=turn_app.a_uri,
        phase="completed",
        at_ms=clock["now"],
        started_at_ms=started_at_ms,
    )


def _observed_seq(events: list[dict[str, Any]]) -> list[int]:
    return [item["seq"] for item in events]


def test_seq_survives_full_restart(actor_host, tmp_path: Path) -> None:
    """(a) one counter for both emitters; (b) a restart clears the high water."""

    # (a) headless and interactive turns interleave on one strict counter.
    clock = {"now": 5_000}
    app = _TurnApp(tmp_path / "a", clock, inbox_path=tmp_path / "inbox.sqlite3", actor_host=actor_host)
    try:
        _online(app)
        projection = HarnessDelivery("d1", "conv", X_URI, app.a_uri, "req")
        result = HarnessResult(
            "d1", app.a_uri, HarnessResultStatus.COMPLETED, output="ok"
        )
        for index in range(4):
            if index % 2 == 0:
                _carrier_turn(app, clock, 10)
            else:
                clock["now"] = clock["now"] + 10
                TurnObserver(app.hooks)(
                    projection, result, turn_id=f"turn-{clock['now']}", started_at_ms=clock["now"] - 5,
                    ended_at_ms=clock["now"],
                )
        assert app.recorder.wait_for(
            lambda: len(app.recorder.events) == 6
        )
        seqs = _observed_seq(app.recorder.events)
        assert seqs == sorted(seqs) and len(set(seqs)) == 6
        assert {item["source"] for item in app.recorder.events} == {"daemon.turns"}
    finally:
        app.close()

    # (b) full restart: new emitter AND new consumer over the same inbox file.
    stale: list[tuple[str, dict[str, object]]] = []
    clock = _wall_clock()
    first = _TurnApp(
        tmp_path / "b1", clock, inbox_path=tmp_path / "restart.sqlite3", actor_host=actor_host
    )
    try:
        for _ in range(55):
            first.hooks.sequence()  # the first life runs the counter past 50
    finally:
        assert first.bus.close(5.0)
        first.app._close()
        first.inbox.close()

    def factory(port: Any) -> ReplyReminderConsumer:
        def capture(level: str, component: str, event: str, **fields: object) -> None:
            stale.append((event, dict(fields)))

        return ReplyReminderConsumer(port=port, logger=capture)

    second = _TurnApp(
        tmp_path / "b2",
        clock,
        inbox_path=tmp_path / "restart.sqlite3",
        reminder_factory=factory, actor_host=actor_host,
    )
    try:
        _online(second)
        _request(second)
        started_at_ms = clock["now"]
        TurnObserver(second.hooks).observe_carrier_turn(
            turn_id="test-carrier", actor=second.a_uri,
            phase="started",
            at_ms=started_at_ms,
            started_at_ms=started_at_ms,
        )
        second.app.handle(
            "message.pending.list",
            {"actor": A_NAME, "sessionRef": "session-1", "fetched": True},
        )
        clock["now"] = clock["now"] + 60_000
        TurnObserver(second.hooks).observe_carrier_turn(
            turn_id="test-carrier", actor=second.a_uri,
            phase="completed",
            at_ms=clock["now"],
            started_at_ms=started_at_ms,
        )

        assert second.recorder.wait_for(
            lambda: len(second.recorder.of("turn.completed")) == 1
        )
        # The new consumer accepts the restarted counter (seq restarts at 0):
        # the reminder is written and no stale replay is logged.
        assert second.recorder.of("turn.completed")[0]["seq"] < 5
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(second.inbox.system_notices(second.a_uri)) < 1:
            time.sleep(0.01)
        notices = second.inbox.system_notices(second.a_uri)
        assert len(notices) == 1
        assert "r1" in notices[0].summary
        assert [name for name, _fields in stale if name == "reply_reminder.stale_replay"] == []
    finally:
        second.close()


def test_concurrent_publishes_keep_seq_order_per_lane(
    actor_host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two racing publishers cannot hand the lane a lower seq after a higher."""

    clock = _wall_clock()
    logged: list[str] = []

    def factory(port: Any) -> ReplyReminderConsumer:
        def capture(level: str, component: str, event: str, **fields: object) -> None:
            logged.append(event)

        return ReplyReminderConsumer(port=port, logger=capture)

    app = _TurnApp(tmp_path, clock, reminder_factory=factory, actor_host=actor_host)
    try:
        _online(app)
        _request(app, "r1")
        TurnObserver(app.hooks).observe_carrier_turn(
            turn_id="test-carrier", actor=app.a_uri,
            phase="started",
            at_ms=clock["now"],
            started_at_ms=clock["now"],
        )
        app.app.handle(
            "message.pending.list",
            {"actor": A_NAME, "sessionRef": "session-1", "fetched": True},
        )

        original_sequence = app.hooks.sequence
        state = {"first": True}

        def slow_first_sequence() -> int:
            # The first caller stalls AFTER sequence() has allocated and
            # BEFORE bus.publish (the real interleaving window).  With the
            # publish critical section this stall holds the lock, so the
            # second publisher cannot overtake; without it the lane sees
            # [1, 0].
            value = original_sequence()
            if state["first"]:
                state["first"] = False
                time.sleep(0.25)
            return value

        monkeypatch.setattr(app.hooks, "sequence", slow_first_sequence)

        started = threading.Barrier(2)

        def publish(delivery_id: str) -> None:
            started.wait(2.0)
            TurnObserver(app.hooks).observe_carrier_turn(
                turn_id="test-carrier", actor=app.a_uri,
                phase="completed",
                at_ms=clock["now"] + 60_000,
                started_at_ms=clock["now"],
                delivery_id=delivery_id,
            )

        threads = [
            threading.Thread(target=publish, args=(name,), daemon=True)
            for name in ("d1", "d2")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5.0)

        assert app.recorder.wait_for(
            lambda: len(app.recorder.of("turn.completed")) == 2
        )
        completed = app.recorder.of("turn.completed")
        seqs = _observed_seq(completed)
        assert seqs == sorted(seqs)  # the lane never sees [1, 0]
        assert {item["payload"]["deliveryId"] for item in completed} == {"d1", "d2"}

        # Both deliveries entered the WP7 consumer's judgment (no stale
        # rejection): one reminder for r1, no stale_replay log line.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not app.inbox.system_notices(app.a_uri):
            time.sleep(0.01)
        assert len(app.inbox.system_notices(app.a_uri)) == 1
        assert "reply_reminder.stale_replay" not in logged
    finally:
        app.close()


def test_mixed_emitters_under_threads_stay_monotonic(actor_host, tmp_path: Path) -> None:
    clock = {"now": 5_000}
    app = _TurnApp(tmp_path, clock, actor_host=actor_host)
    try:
        _online(app)
        projection = HarnessDelivery("d-mix", "conv", X_URI, app.a_uri, "req")
        result = HarnessResult(
            "d-mix", app.a_uri, HarnessResultStatus.COMPLETED, output="ok"
        )
        errors: list[BaseException] = []

        def headless() -> None:
            for _ in range(100):
                try:
                    TurnObserver(app.hooks)(
                        projection,
                        result,
                        turn_id=f"turn-{clock['now']}", started_at_ms=clock["now"],
                        ended_at_ms=clock["now"] + 1,
                    )
                except BaseException as error:  # noqa: BLE001
                    errors.append(error)

        def interactive() -> None:
            for index in range(100):
                try:
                    TurnObserver(app.hooks).observe_carrier_turn(
                        turn_id="test-carrier", actor=app.a_uri,
                        phase="completed",
                        at_ms=clock["now"] + 2,
                        started_at_ms=clock["now"],
                        delivery_id=f"ipc-{index}",
                    )
                except BaseException as error:  # noqa: BLE001
                    errors.append(error)

        def interceptor() -> None:
            for _ in range(100):
                try:
                    app.hooks.sequence()  # the delivery.prepared intercept
                except BaseException as error:  # noqa: BLE001
                    errors.append(error)

        threads = [
            threading.Thread(target=headless),
            threading.Thread(target=interactive),
            threading.Thread(target=interceptor),
            threading.Thread(target=interactive),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30.0)
        assert errors == []

        assert app.recorder.wait_for(
            lambda: len(app.recorder.events) >= 300, timeout=30.0
        )
        seqs = _observed_seq(app.recorder.events)
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)
        assert {item["source"] for item in app.recorder.events} == {"daemon.turns"}
    finally:
        app.close()
