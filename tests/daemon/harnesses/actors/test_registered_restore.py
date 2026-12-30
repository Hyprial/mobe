"""A daemon registers what it must restore, serves, and decides later.

Every test counts real launcher calls and live processes: whatever a user does
to a target that is held, queued or starting, one Agent never has two processes
and each target settles its batch exactly once.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.runtime.harness.actor.behaviors import process_events
from mobe.core.runtime.ports import HarnessDelivery
from mobe.kernel import HarnessLaunchSpec, ipc_errors
from tests.daemon.application.restore.test_daemon_restore_settlement import (
    _StubDesiredState,
)
from tests.daemon.harnesses.actors.authority.support import _envelope

_BATCH = "restore-after-boot"
_WAIT = 10.0


class _Process:
    pid = None

    def __init__(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False


class _ReadingProcess(_Process):
    """A process that takes messages."""

    dispatch_ready = True

    def __init__(self) -> None:
        super().__init__()
        self.received: list[HarnessDelivery] = []

    def enqueue(self, delivery: HarnessDelivery) -> bool:
        self.received.append(delivery)
        return True

    def drain_results(self, limit: int | None = None) -> tuple[object, ...]:
        return ()

    def interrupt(self, delivery_id: str, *, timeout: float = 1.0) -> bool:
        return True


class _Launcher:
    """Named targets block until the test releases them; the rest return."""

    def __init__(self, *blocked: str, process: type[_Process] = _Process) -> None:
        self.process = process
        self.gates = {name: threading.Event() for name in blocked}
        self.broken: set[str] = set()
        self.calls: Counter[str] = Counter()
        self.processes: dict[str, list[_Process]] = {}

    def start(self, spec: HarnessLaunchSpec) -> _Process:
        self.calls[spec.name] += 1
        gate = self.gates.get(spec.name)
        if gate is not None:
            gate.wait()
        if spec.name in self.broken:
            raise RuntimeError(f"{spec.name} refuses to start")
        process = self.process()
        self.processes.setdefault(spec.name, []).append(process)
        return process

    def live(self, name: str) -> int:
        return sum(process.running for process in self.processes.get(name, ()))


def _spec(name: str) -> HarnessLaunchSpec:
    return HarnessLaunchSpec(harness="pi", name=name, headless=True)


def _eventually(predicate: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + _WAIT
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.01)


class _Fleet:
    def __init__(self, launcher: _Launcher, **options) -> None:
        self.launcher = launcher
        options.setdefault("start_timeout_seconds", 60.0)
        self.runtime = ManagedHarnessRuntime(
            launcher, restart_backoff_seconds=0.0, **options
        )
        self.facade = self.runtime._facade
        self.stopped = False

    def stop(self, timeout: float) -> None:
        self.stopped = True
        self.runtime.stop(timeout)

    def register(self, *names: str) -> tuple[str, ...]:
        return self.facade.register_restore(_BATCH, tuple(map(_spec, names)))

    def release(self, *names: str) -> None:
        for name in names:
            assert self.facade.decide_restore(_BATCH, f"pi:{name}", _spec(name))

    def drop(self, name: str) -> bool:
        return self.facade.decide_restore(_BATCH, f"pi:{name}", None)

    def row(self, name: str) -> dict[str, object] | None:
        return next(
            (row for row in self.runtime.status() if row["name"] == name), None
        )

    def running(self, name: str) -> bool:
        row = self.row(name)
        return row is not None and bool(row["running"])

    def summary(self) -> tuple[int, int, int, int]:
        _eventually(lambda: self.facade._actor.restore_result(_BATCH), "settlement")
        result = self.facade._actor.restore_result(_BATCH)
        return result.attempted, result.restored, result.failed, result.deferred


@pytest.fixture
def fleet() -> Iterator[Callable[..., _Fleet]]:
    created: list[_Fleet] = []

    def build(launcher: _Launcher, **options) -> _Fleet:
        created.append(_Fleet(launcher, **options))
        return created[-1]

    yield build
    for item in created:
        for gate in item.launcher.gates.values():
            gate.set()
        if not item.stopped:
            item.stop(5.0)


def test_registered_targets_show_as_starting_and_nothing_starts(fleet) -> None:
    held = fleet(_Launcher())

    assert held.register("a", "b") == ("pi:a", "pi:b")

    assert [held.row(name)["starting"] for name in ("a", "b")] == [True, True]
    held.facade.reconcile()
    assert not held.launcher.calls
    assert held.facade._actor.restore_result(_BATCH) is None


def test_each_decision_settles_its_target_once(fleet) -> None:
    held = fleet(_Launcher())
    held.register("a", "b")

    held.release("a")
    assert held.drop("b")

    assert held.summary() == (2, 1, 0, 1)
    assert held.running("a")
    assert held.row("b") is None
    assert not held.drop("a")
    assert held.launcher.calls == {"a": 1}


def test_a_user_start_takes_over_a_held_target(fleet) -> None:
    held = fleet(_Launcher())
    held.register("a")

    assert held.facade.start(_spec("a"))

    assert held.summary() == (1, 0, 0, 1)
    assert not held.facade.decide_restore(_BATCH, "pi:a", _spec("a"))
    assert held.launcher.calls == {"a": 1}
    assert held.running("a")


def test_a_taken_over_target_keeps_its_ordinary_retries(fleet) -> None:
    held = fleet(_Launcher())
    held.launcher.broken.add("a")
    held.register("a")

    with pytest.raises(RuntimeError, match="private terminal host is unavailable"):
        held.facade.start(_spec("a"))
    held.launcher.broken.clear()

    _eventually(
        lambda: held.facade.reconcile() is not None and held.running("a"), "retry"
    )
    assert held.launcher.live("a") == 1


def test_a_second_start_is_refused_while_the_restore_start_runs(fleet) -> None:
    held = fleet(_Launcher("a"))
    held.register("a")
    held.release("a")
    _eventually(lambda: held.launcher.calls["a"], "restore start")

    with pytest.raises(RuntimeError) as refused:
        held.facade.start(_spec("a"))

    assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
    held.launcher.gates["a"].set()
    assert held.summary() == (1, 1, 0, 0)
    assert held.launcher.calls == {"a": 1}
    assert held.running("a")


def test_stop_then_start_never_leaves_two_processes(fleet) -> None:
    held = fleet(_Launcher("a"))
    held.register("a")
    held.release("a")
    _eventually(lambda: held.launcher.calls["a"], "restore start")

    assert held.facade.remove("pi", "a")
    assert held.summary() == (1, 0, 0, 1)
    with pytest.raises(RuntimeError) as refused:
        held.facade.start(_spec("a"))
    assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS

    held.launcher.gates["a"].set()
    _eventually(lambda: held.launcher.processes.get("a"), "late process")
    _eventually(lambda: held.launcher.live("a") == 0, "late process cleanup")
    _eventually(lambda: not held.facade._actor._restore_starts, "custody release")
    assert held.facade.start(_spec("a"))
    assert held.launcher.live("a") == 1


@pytest.mark.parametrize("kind", ["start", "restore"])
def test_a_start_the_full_io_port_refuses_is_settled(fleet, kind) -> None:
    rows = {("pi", name, None): "running" for name in "ab"}
    held = fleet(_Launcher(), desired_state=_StubDesiredState(set(), rows))
    held.register("a", "b")
    port, slots = held.facade._actor._io, 0
    while port._start_slots.acquire(blocking=False):
        slots += 1
    try:
        if kind == "restore":
            held.release("a", "b")
            assert held.summary() == (2, 0, 2, 0)
        else:
            with pytest.raises(RuntimeError, match="overloaded"):
                held.facade.start(_spec("a"))
        assert not held.row("a").get("starting")
    finally:
        port._start_slots.release(slots)
    assert not held.launcher.calls

    assert held.facade.start(_spec("a"))
    assert (held.launcher.calls["a"], held.launcher.live("a")) == (1, 1)


def test_a_late_restore_process_is_stopped_again_until_it_ends(fleet, monkeypatch) -> None:
    held = fleet(_Launcher("a"), start_timeout_seconds=0.3)
    stop = _Process.stop
    failed = threading.Event()

    def stop_the_second_time(process: _Process) -> None:
        if not failed.is_set():
            failed.set()
            raise RuntimeError("the process did not stop")
        stop(process)

    monkeypatch.setattr(_Process, "stop", stop_the_second_time)
    held.register("a")
    held.release("a")
    _eventually(lambda: held.row("a").get("state") == "failed", "start timeout")
    held.launcher.gates["a"].set()
    assert failed.wait(_WAIT)

    _eventually(
        lambda: held.facade.reconcile() is not None and not held.facade._actor._start_inflight,
        "the next stop",
    )
    assert held.launcher.live("a") == 0
    assert held.facade.start(_spec("a"))
    assert held.launcher.live("a") == 1


def test_a_decision_during_a_user_start_starts_nothing(fleet) -> None:
    held = fleet(_Launcher("a"))
    held.register("a")
    with ThreadPoolExecutor(1) as caller:
        started = caller.submit(held.facade.start, _spec("a"))
        try:
            _eventually(lambda: held.launcher.calls["a"], "user start")
            decided = held.facade.decide_restore(_BATCH, "pi:a", _spec("a"))
            returned = started.done()
        finally:
            held.launcher.gates["a"].set()
        assert started.result(_WAIT)

    assert (decided, returned) == (False, False)
    assert held.summary() == (1, 0, 0, 1)
    assert held.launcher.calls == {"a": 1}
    assert held.launcher.live("a") == 1


def _user_start_times_out(held: _Fleet) -> None:
    with pytest.raises(TimeoutError, match="harness start did not complete"):
        held.facade.start(_spec("a"))


def _restore_start_times_out(held: _Fleet, settlement: str = "earlier") -> None:
    held.facade.register_restore(settlement, (_spec("a"),))
    assert held.facade.decide_restore(settlement, "pi:a", _spec("a"))
    _eventually(lambda: held.row("a").get("state") == "failed", "start timeout")


def _same_restore_times_out(held: _Fleet) -> None:
    _restore_start_times_out(held, _BATCH)
    _eventually(lambda: held.facade._actor.restore_result(_BATCH), "settlement")


def _restore_start_is_removed(held: _Fleet) -> None:
    held.facade.register_restore("earlier", (_spec("a"),))
    assert held.facade.decide_restore("earlier", "pi:a", _spec("a"))
    _eventually(lambda: held.launcher.calls["a"], "restore start")
    assert held.facade.remove("pi", "a")


@pytest.mark.parametrize(
    "leave_unfinished",
    [
        _user_start_times_out,
        _restore_start_times_out,
        _same_restore_times_out,
        _restore_start_is_removed,
    ],
)
def test_registering_again_never_joins_an_unfinished_start(
    fleet, leave_unfinished
) -> None:
    held = fleet(_Launcher("a"), start_timeout_seconds=0.3)
    leave_unfinished(held)

    owned = held.register("a")
    decided = held.facade.decide_restore(_BATCH, "pi:a", _spec("a"))
    held.launcher.gates["a"].set()
    _eventually(lambda: not held.facade._actor._start_inflight, "start custody release")

    assert held.launcher.calls == {"a": 1}
    assert held.launcher.live("a") == 0
    assert (owned, decided) == ((), False)


def test_a_repeated_registration_keeps_the_one_batch(fleet) -> None:
    held = fleet(_Launcher())
    assert held.register("a", "b") == ("pi:a", "pi:b")
    held.release("b")
    _eventually(lambda: held.running("b"), "restore start")

    assert held.register("a", "b") == ("pi:a",)
    assert held.facade._actor.restore_result(_BATCH) is None
    held.release("a")

    assert held.summary() == (2, 2, 0, 0)
    assert held.register("a", "b") == ()
    assert held.summary() == (2, 2, 0, 0)
    assert held.launcher.calls == {"a": 1, "b": 1}


def test_a_removed_held_target_never_starts(fleet) -> None:
    held = fleet(_Launcher())
    held.register("a")

    assert held.facade.remove("pi", "a")

    assert held.summary() == (1, 0, 0, 1)
    assert not held.facade.decide_restore(_BATCH, "pi:a", _spec("a"))
    held.facade.reconcile()
    assert not held.launcher.calls


def test_registration_leaves_a_running_agent_alone(fleet) -> None:
    held = fleet(_Launcher())
    held.facade.start(_spec("a"))

    assert held.register("a", "b") == ("pi:b",)
    held.release("b")

    assert held.summary() == (2, 1, 0, 1)
    assert held.launcher.calls == {"a": 1, "b": 1}


def test_stuck_starts_fill_only_the_start_lane(fleet) -> None:
    stuck = ("s0", "s1", "s2", "s3")
    logs: list[tuple[str, dict[str, object]]] = []
    held = fleet(
        _Launcher(*stuck),
        start_timeout_seconds=0.3,
        orphan_logger=lambda _level, _component, event, **fields: logs.append(
            (event, fields)
        ),
    )
    held.facade.start(_spec("up"))
    held.register(*stuck, "next", "unwanted")
    held.release(*stuck, "next", "unwanted")
    _eventually(
        lambda: all(held.row(name).get("state") == "failed" for name in stuck),
        "start timeouts",
    )

    assert held.facade.remove("pi", "up")
    assert held.facade.remove("pi", "unwanted")

    assert held.launcher.live("up") == 0
    assert held.row("next")["starting"]
    assert held.launcher.calls["next"] == 0
    holding = [f"pi:{name}" for name in stuck]

    def reports() -> list[dict[str, object]]:
        return [f for event, f in logs if event == "harness.start.threads_stuck"]

    _eventually(lambda: len(reports()) >= 2, "stuck start reports")
    assert reports() == [
        {"holding": holding, "waiting": ["pi:next", "pi:unwanted"]},
        {"holding": holding, "waiting": ["pi:next"]},
    ]
    held.launcher.gates["s0"].set()
    _eventually(lambda: held.running("next"), "next start")
    assert held.summary() == (6, 1, 4, 1)
    assert held.launcher.calls["unwanted"] == 0


def test_a_user_start_waiting_for_a_thread_is_not_timed(fleet) -> None:
    held = fleet(_Launcher("s0"), start_timeout_seconds=0.3, start_max_workers=1)
    held.register("s0")
    held.release("s0")
    _eventually(lambda: held.row("s0").get("state") == "failed", "start timeout")
    outcome: list[object] = []

    def start() -> None:
        try:
            outcome.append(held.facade.start(_spec("user")))
        except BaseException as error:  # noqa: BLE001 - asserted below
            outcome.append(error)

    caller = threading.Thread(target=start, daemon=True)
    caller.start()
    _eventually(lambda: held.row("user"), "user start admission")
    caller.join(1.0)

    assert not outcome, "a start that has no thread yet was reported"
    assert held.row("user")["starting"]
    held.launcher.gates["s0"].set()
    caller.join(_WAIT)
    assert outcome == [True]


def test_stopping_mid_restore_starts_nothing_more(fleet) -> None:
    held = fleet(_Launcher("s0"), start_max_workers=1)
    held.register("s0", "queued", "held")
    held.release("s0", "queued")
    _eventually(lambda: held.launcher.calls["s0"], "restore start")
    stopping = threading.Thread(target=held.stop, args=(_WAIT,), daemon=True)

    stopping.start()
    _eventually(lambda: held.facade._actor._closing, "closing")
    held.launcher.gates["s0"].set()
    stopping.join(_WAIT * 2)

    assert not stopping.is_alive()
    assert held.launcher.calls == {"s0": 1}
    assert held.launcher.live("s0") == 0


class _SlowFailureWrite(_StubDesiredState):
    def __init__(self) -> None:
        super().__init__(set(), {("pi", "a", None): "running"})
        self.writing = threading.Event()
        self.write = threading.Event()

    def mark_harness_failed(self, harness, name, member=None) -> bool:
        self.writing.set()
        self.write.wait()
        return False


def test_removing_a_target_while_its_failure_is_written_keeps_the_batch(fleet) -> None:
    desired = _SlowFailureWrite()
    held = fleet(_Launcher(), desired_state=desired)
    held.launcher.broken.add("a")
    held.register("a", "b")
    held.release("a")
    assert desired.writing.wait(_WAIT)

    assert held.facade.remove("pi", "a")
    desired.write.set()
    held.release("b")

    assert held.summary() == (2, 1, 1, 0)


class _StartTimers:
    """Stands in for the start timers; ``pass_seconds`` is their clock."""

    def __init__(self) -> None:
        self.now = 0.0
        self.running: list[_StartTimers._Timer] = []

    class _Timer:
        def __init__(self, clock: _StartTimers, seconds: float, elapsed: Callable[[], None]) -> None:
            self.clock, self.seconds, self.elapsed = clock, seconds, elapsed
            self.daemon = False

        def start(self) -> None:
            self.due = self.clock.now + self.seconds
            self.clock.running.append(self)

        def cancel(self) -> None:
            if self in self.clock.running:
                self.clock.running.remove(self)

    def timer(self, seconds: float, elapsed: Callable[[], None]) -> _Timer:
        return self._Timer(self, seconds, elapsed)

    def pass_seconds(self, seconds: float) -> None:
        self.now += seconds
        for timer in [item for item in self.running if item.due <= self.now]:
            timer.cancel()
            timer.elapsed()


@pytest.fixture
def start_timers(monkeypatch) -> _StartTimers:
    timers = _StartTimers()
    monkeypatch.setattr(process_events, "threading", SimpleNamespace(Timer=timers.timer))
    return timers


@pytest.mark.parametrize("seconds", [61, 179])
def test_a_restored_agent_that_needs_more_than_a_minute_comes_back(
    fleet, start_timers, seconds
) -> None:
    held = fleet(_Launcher("a"))
    held.register("a")
    held.release("a")
    _eventually(lambda: start_timers.running, "restore start timer")

    start_timers.pass_seconds(seconds)
    held.facade.reconcile()
    assert held.row("a")["starting"]
    held.launcher.gates["a"].set()

    assert held.summary() == (1, 1, 0, 0)
    assert (held.launcher.calls["a"], held.launcher.live("a")) == (1, 1)


def test_a_restored_agent_fails_after_three_minutes_and_is_not_tried_again(
    fleet, start_timers
) -> None:
    held = fleet(_Launcher("a"))
    held.register("a")
    held.release("a")
    _eventually(lambda: start_timers.running, "restore start timer")

    start_timers.pass_seconds(180)

    assert held.summary() == (1, 0, 1, 0)
    row = held.row("a")
    assert row["state"] == "failed"
    assert "did not complete within 180s" in str(row)
    held.launcher.gates["a"].set()
    _eventually(lambda: not held.facade._actor._start_inflight, "start custody release")
    held.facade.reconcile()
    assert (held.launcher.calls["a"], held.launcher.live("a")) == (1, 0)


def test_one_stuck_restore_leaves_the_others_running_and_reading(
    fleet, start_timers
) -> None:
    others = tuple(f"o{number}" for number in range(6))
    held = fleet(_Launcher("slow", process=_ReadingProcess), start_max_workers=4)
    held.register("slow", *others)
    held.release("slow")
    _eventually(lambda: start_timers.running, "restore start timer")
    start_timers.pass_seconds(100)

    held.release(*others)

    _eventually(lambda: all(map(held.running, others)), "the other Agents")
    for name in others:
        message = HarnessDelivery(f"to-{name}", "conversation", "sender", name, "hello")
        assert held.runtime.dispatch(_envelope(message, member=name))
        assert held.launcher.processes[name][0].received == [message]
    assert start_timers.now == 100
    assert held.row("slow")["starting"]


def test_a_start_by_hand_still_fails_after_one_minute(fleet, start_timers) -> None:
    held = fleet(_Launcher("a"))
    with ThreadPoolExecutor(1) as caller:
        started = caller.submit(held.facade.start, _spec("a"))
        _eventually(lambda: start_timers.running, "start timer")
        start_timers.pass_seconds(60)
        try:
            with pytest.raises(TimeoutError, match="did not complete within 60s"):
                started.result(_WAIT)
        finally:
            held.launcher.gates["a"].set()
