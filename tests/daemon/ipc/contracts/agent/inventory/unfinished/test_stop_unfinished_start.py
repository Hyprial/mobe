"""``agent.stop`` ends a start that no saved row shows yet (#2528).

A first start is saved only once it succeeds.  Until then the running start
operation owns its retries, so ``stop`` has to end that operation: before this
fix it answered success while the operation kept launching new processes.
A restart after a crash is the third case: its saved row is removed, but no
process was known yet, so ``stop`` answered success while one was starting.
If that restart was ready and only waited for the next timer tick, its process
was lost for good: no later ``stop`` could find it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import pytest

from mobe.core.app.application.actors import lifecycle_ops
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.harnesses.actors.authority.support import _Process

_WAIT = 20.0
_QUIET = 2.0


class _Launches:
    def __init__(self) -> None:
        self.starts = 0
        self.processes: list[_Process] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.broken = False

    def start(self, _spec: Any) -> _Process:
        self.starts += 1
        self.entered.set()
        if self.broken:
            raise RuntimeError("the worker cannot start")
        self.release.wait()
        process = _Process()
        self.processes.append(process)
        return process

    def live(self) -> int:
        return sum(process.running for process in self.processes)


def _eventually(predicate: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + _WAIT
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.02)


@pytest.fixture
def starting(app, pinned_binary, lifecycle_host, tmp_path) -> Iterator[Callable[..., Any]]:
    launches = _Launches()
    lifecycle_host(launches.start)
    pool = ThreadPoolExecutor(1)

    def begin(*, broken: bool) -> tuple[_Launches, Future]:
        launches.broken = broken
        started = pool.submit(
            app.handle, "agent.start", {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
        )
        assert launches.entered.wait(_WAIT), "the first start never began"
        return launches, started

    yield begin
    launches.release.set()
    pool.shutdown()


def _stop_one(app: Any) -> Any:
    return app.handle("agent.stop", {"name": "foo"})


def _stop_all(app: Any) -> Any:
    return app.handle("down", {"all": True, "agentsOnly": True})


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_ends_the_retries_of_a_start_that_keeps_failing(app, starting, stop) -> None:
    launches, started = starting(broken=True)

    stopped = stop(app)
    seen = launches.starts
    time.sleep(_QUIET)

    assert stopped["ok"] and stopped["removed"] == ["pi:foo"]
    assert launches.starts == seen
    with pytest.raises(DaemonRequestError):
        started.result(_WAIT)
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_ends_a_start_whose_failure_is_still_being_saved(
    app, starting, stop, monkeypatch
) -> None:
    """The retry is scheduled after the stop, and is due before the undo is saved."""

    record = app.desired_state.record_harness_lifecycle_failure
    undo = app.desired_state.rollback_harness_lifecycle
    saving = threading.Event()

    def record_after_the_stop(*args: Any, **kwargs: Any) -> Any:
        if not saving.is_set():
            saving.set()
            fences = app._harnesses.actor._lifecycle_ensure_failure_fences
            _eventually(lambda: len(fences), "the stop")
        return record(*args, **kwargs)

    def undo_after_the_retry(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.5)
        return undo(*args, **kwargs)

    monkeypatch.setattr(app.desired_state, "record_harness_lifecycle_failure", record_after_the_stop)
    monkeypatch.setattr(app.desired_state, "rollback_harness_lifecycle", undo_after_the_retry)
    launches, started = starting(broken=True)
    assert saving.wait(_WAIT)

    assert stop(app)["removed"] == ["pi:foo"]
    time.sleep(_QUIET)

    assert launches.starts == 1
    with pytest.raises(DaemonRequestError):
        started.result(_WAIT)
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_says_so_while_the_first_start_has_not_returned(
    app, starting, stop, monkeypatch
) -> None:
    launches, started = starting(broken=False)
    monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)

    with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:foo") as refused:
        stop(app)
    launches.release.set()

    assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
    with pytest.raises(DaemonRequestError):
        started.result(_WAIT)
    _eventually(lambda: launches.processes and not launches.live(), "the late process's stop")
    time.sleep(_QUIET)
    assert (launches.starts, launches.live()) == (1, 0)
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_says_so_while_a_crashed_agent_is_being_restarted(
    app, pinned_binary, lifecycle_host, tmp_path, stop, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    start = {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
    assert app.handle("agent.start", start)["running"]
    launches.release.clear()
    launches.entered.clear()
    launches.processes[0].running = False
    _eventually(lambda: app._harnesses.reconcile() or launches.entered.is_set(), "the restart")
    assert launches.entered.wait(_WAIT)
    monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)

    try:
        with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:foo") as refused:
            stop(app)
        with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:foo"):
            stop(app)
        with pytest.raises(DaemonRequestError) as again:
            app.handle("agent.start", start)
    finally:
        launches.release.set()

    assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
    assert again.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
    assert "has not finished stopping" in str(again.value)
    _eventually(lambda: len(launches.processes) == 2 and not launches.live(), "the late process's stop")
    time.sleep(_QUIET)
    assert (launches.starts, launches.live()) == (2, 0)
    assert app.desired_state.load().harnesses == ()


def _crash_until_ready_again(app: Any, launches: _Launches, start: dict[str, str]) -> None:
    """Leave the restarted process ready but not yet taken over by a timer tick.

    Nothing ticks here except this helper, so the state stays put.
    """

    assert app.handle("agent.start", start)["running"]
    launches.processes[0].running = False
    deadline = time.monotonic() + _WAIT
    while launches.starts < 2:
        assert time.monotonic() < deadline, "the restart never began"
        app._harnesses.reconcile()
        time.sleep(0.02)
    actor = app._harnesses.actor
    _eventually(
        lambda: actor._records["pi:foo"].completed_start is not None, "the restart's readiness"
    )
    assert actor._records["pi:foo"].process is None


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_ends_a_restart_that_is_ready_but_not_taken_over(
    app, pinned_binary, lifecycle_host, tmp_path, stop
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    start = {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
    _crash_until_ready_again(app, launches, start)

    assert stop(app)["removed"] == ["pi:foo"]

    assert (launches.starts, launches.live()) == (2, 0)
    assert app.handle("agent.start", start)["running"]
    assert (launches.starts, launches.live()) == (3, 1)


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_ends_a_restart_that_gets_ready_while_it_is_being_stopped(
    app, pinned_binary, lifecycle_host, tmp_path, stop, monkeypatch
) -> None:
    """The actor has the stop and saves it; only then does the restart get ready."""

    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    start = {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
    assert app.handle("agent.start", start)["running"]
    launches.release.clear()
    launches.entered.clear()
    launches.processes[0].running = False
    _eventually(lambda: app._harnesses.reconcile() or launches.entered.is_set(), "the restart")
    actor = app._harnesses.actor
    save = app.desired_state.apply_harness_lifecycle
    late: list[bool] = []

    def save_after_the_restart_is_ready(*args: Any, **kwargs: Any) -> Any:
        if not late:
            assert not launches.release.is_set()
            launches.release.set()
            _eventually(
                lambda: actor._records["pi:foo"].completed_start is not None,
                "the restart's readiness",
            )
            late.append(True)
        return save(*args, **kwargs)

    monkeypatch.setattr(app.desired_state, "apply_harness_lifecycle", save_after_the_restart_is_ready)

    assert stop(app)["removed"] == ["pi:foo"]

    assert late == [True]
    assert (launches.starts, launches.live()) == (2, 0)


def test_starting_such_a_restart_again_keeps_the_one_process(
    app, pinned_binary, lifecycle_host, tmp_path
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    start = {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
    _crash_until_ready_again(app, launches, start)

    assert app.handle("agent.start", start)["running"]
    app._harnesses.reconcile()

    assert launches.live() == 1
    assert "error" not in app._harnesses.status()[0]


def test_a_stopped_first_start_can_be_started_again(app, starting, tmp_path) -> None:
    launches, started = starting(broken=True)
    assert _stop_one(app)["removed"] == ["pi:foo"]
    with pytest.raises(DaemonRequestError):
        started.result(_WAIT)

    launches.broken = False
    launches.release.set()
    again = app.handle("agent.start", {"name": "foo", "harness": "pi", "cwd": str(tmp_path)})

    assert again["running"] and launches.live() == 1
