"""Late moments of a start in which ``agent.stop`` must not lose a process (#2528).

A start that just succeeded is being saved: ending it then used to undo the row
and forget the live process, while both commands answered success.  A process
that arrives after the stop and cannot be stopped at once used to be given up,
which also refused every later start.  ``down all`` stops interactive Agents
too, so it waits for their restarts as well.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any

import pytest

from mobe.core.app.application.actors import lifecycle_ops
from mobe.core.runtime.agent import HarnessMemberOwnerConflict, StoppedHarnessSuperseded
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.harnesses.actors.authority.support import _Process

from .test_stop_unfinished_start import _WAIT, _Launches, _eventually, _stop_all, _stop_one


@dataclass
class _Stubborn(_Process):
    """Its first stop fails and leaves it running."""

    def stop(self) -> None:
        if not self.stops:
            self.stops += 1
            raise RuntimeError("the process did not stop")
        super().stop()


class _StubbornLaunches(_Launches):
    def start(self, spec: Any) -> _Process:
        super().start(spec)
        self.processes[-1] = _Stubborn()
        return self.processes[-1]


def _handled_stop(app: Any, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Set once the actor has handled the first step of a stop."""

    actor = app._harnesses.actor
    handle = actor._on_end_unfinished_starts
    handled = threading.Event()

    def observed(command: Any) -> None:
        handle(command)
        handled.set()

    monkeypatch.setattr(actor, "_on_end_unfinished_starts", observed)
    return handled


def _start(tmp_path: Any) -> dict[str, str]:
    return {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
@pytest.mark.parametrize(
    "outcome",
    [
        "saved",
        "not saved",
        HarnessMemberOwnerConflict("the member is occupied"),
        StoppedHarnessSuperseded("the member changed"),
        OSError("the disk is full"),
    ],
    ids=["saved", "not-saved", "owner-conflict", "superseded", "disk-error"],
)
def test_stop_ends_a_start_whose_success_is_still_being_saved(
    app, pinned_binary, lifecycle_host, tmp_path, stop, outcome, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    handled = _handled_stop(app, monkeypatch)
    save = app.desired_state.confirm_harness_lifecycle
    saving = threading.Event()

    def save_after_the_stop(*args: Any, **kwargs: Any) -> Any:
        saving.set()
        assert handled.wait(_WAIT)
        if isinstance(outcome, Exception):
            raise outcome
        return save(*args, **kwargs) if outcome == "saved" else False

    monkeypatch.setattr(app.desired_state, "confirm_harness_lifecycle", save_after_the_stop)
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(app.handle, "agent.start", _start(tmp_path))
        assert saving.wait(_WAIT)
        assert launches.live() == 1

        assert stop(app)["removed"] == ["pi:foo"]

        started.exception(_WAIT)
    assert (launches.starts, launches.live()) == (1, 0)
    assert app.desired_state.load().harnesses == ()
    monkeypatch.setattr(app.desired_state, "confirm_harness_lifecycle", save)
    assert app.handle("agent.start", _start(tmp_path))["running"]
    assert launches.live() == 1


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_ends_a_start_whose_request_is_still_being_saved(
    app, pinned_binary, lifecycle_host, tmp_path, stop, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    handled = _handled_stop(app, monkeypatch)
    apply = app.desired_state.apply_harness_lifecycle
    applying = threading.Event()

    def apply_after_the_stop(*args: Any, **kwargs: Any) -> Any:
        applying.set()
        assert handled.wait(_WAIT)
        return apply(*args, **kwargs)

    monkeypatch.setattr(app.desired_state, "apply_harness_lifecycle", apply_after_the_stop)
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(app.handle, "agent.start", _start(tmp_path))
        assert applying.wait(_WAIT)

        stopped = stop(app)

        assert isinstance(started.exception(_WAIT), DaemonRequestError)
    assert stopped["removed"] == ["pi:foo"]
    assert (launches.starts, launches.live()) == (0, 0)
    assert app.desired_state.load().harnesses == ()
    assert app.handle("agent.start", _start(tmp_path))["running"]
    assert launches.live() == 1


def test_stop_ends_a_start_that_is_being_saved_twice(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    handled = _handled_stop(app, monkeypatch)
    actor = app._harnesses.actor
    submit, apply = actor._on_lifecycle, app.desired_state.apply_harness_lifecycle
    applying = threading.Event()

    def submit_twice(request: Any) -> None:
        submit(request)
        if not applying.is_set():
            submit(request)

    def apply_after_the_stop(*args: Any, **kwargs: Any) -> Any:
        if not applying.is_set():
            _eventually(lambda: saves() == [2], "the second save")
            applying.set()
            assert handled.wait(_WAIT)
        return apply(*args, **kwargs)

    def saves() -> list[int]:
        return [entry[2] for entry in tuple(actor._starts_being_applied.values())]

    monkeypatch.setattr(actor, "_on_lifecycle", submit_twice)
    monkeypatch.setattr(app.desired_state, "apply_harness_lifecycle", apply_after_the_stop)
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(app.handle, "agent.start", _start(tmp_path))
        assert applying.wait(_WAIT)
        monkeypatch.setattr(actor, "_on_lifecycle", submit)

        assert _stop_one(app)["removed"] == ["pi:foo"]

        assert isinstance(started.exception(_WAIT), DaemonRequestError)
    assert (launches.starts, launches.live()) == (0, 0)
    assert app.handle("agent.start", _start(tmp_path))["running"]
    assert launches.live() == 1


def test_a_start_saved_after_the_stop_gave_up_is_stopped_by_the_next_stop(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    save = app.desired_state.confirm_harness_lifecycle
    saving, free = threading.Event(), threading.Event()

    def save_late(*args: Any, **kwargs: Any) -> Any:
        saving.set()
        assert free.wait(_WAIT)
        return save(*args, **kwargs)

    monkeypatch.setattr(app.desired_state, "confirm_harness_lifecycle", save_late)
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(app.handle, "agent.start", _start(tmp_path))
        try:
            assert saving.wait(_WAIT)
            with monkeypatch.context() as patch:
                patch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)
                with pytest.raises(DaemonRequestError, match="stop it again if it still runs"):
                    _stop_one(app)
        finally:
            free.set()
        assert started.result(_WAIT)["running"]

    assert _stop_one(app)["removed"] == ["pi:foo"]
    assert launches.live() == 0


def _restart_under_way(app: Any, launches: _Launches, start: dict[str, str]) -> None:
    launches.release.set()
    assert app.handle("agent.start", start)["running"]
    launches.release.clear()
    launches.entered.clear()


def _crash(app: Any, launches: _Launches) -> None:
    launches.processes[0].running = False
    _eventually(lambda: app._harnesses.reconcile() or launches.entered.is_set(), "the restart")


@pytest.mark.parametrize("stop", [_stop_one, _stop_all])
def test_stop_waits_for_the_restart_of_an_interactive_agent(
    app, pinned_binary, lifecycle_host, tmp_path, stop, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    _restart_under_way(app, launches, _start(tmp_path))
    record = app._harnesses.actor._records["pi:foo"]
    record.spec = replace(record.spec, headless=False)
    _crash(app, launches)
    monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)

    try:
        with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:foo"):
            stop(app)
    finally:
        launches.release.set()

    _eventually(lambda: len(launches.processes) == 2 and not launches.live(), "the late stop")


def _late_first_start(app: Any, launches: _Launches, start: dict[str, str]) -> Any:
    pool = ThreadPoolExecutor(1)
    pool.submit(app.handle, "agent.start", start)
    pool.shutdown(wait=False)
    assert launches.entered.wait(_WAIT)


def _late_restart(app: Any, launches: _Launches, start: dict[str, str]) -> None:
    _restart_under_way(app, launches, start)
    _crash(app, launches)


@pytest.mark.parametrize("begin", [_late_first_start, _late_restart])
def test_a_late_process_that_does_not_stop_at_once_is_stopped_again(
    app, pinned_binary, lifecycle_host, tmp_path, begin: Callable[..., Any], monkeypatch
) -> None:
    launches = _StubbornLaunches()
    lifecycle_host(launches.start)
    start = _start(tmp_path)
    begin(app, launches, start)
    with monkeypatch.context() as patch:
        patch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)
        try:
            with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:foo"):
                _stop_one(app)
        finally:
            launches.release.set()
    _eventually(lambda: launches.processes and launches.processes[-1].stops, "the failed stop")

    actor = app._harnesses.actor
    _eventually(lambda: not app._harnesses.reconcile() and not actor._start_inflight, "the next stop")
    assert not launches.live()

    assert _stop_one(app)["ok"]
    assert app.handle("agent.start", start)["running"]
    assert launches.live() == 1


@pytest.mark.parametrize("begin", [_late_first_start, _late_restart])
def test_a_late_process_is_stopped_after_the_io_port_was_full(
    app, pinned_binary, lifecycle_host, tmp_path, begin: Callable[..., Any], monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    start = _start(tmp_path)
    begin(app, launches, start)
    port = app._harnesses.actor._io
    stop = port.stop
    refused = threading.Event()

    def stop_while_full(*args: Any) -> None:
        if refused.is_set():
            stop(*args)
            return
        held = 0
        while port._slots.acquire(blocking=False):
            held += 1
        try:
            stop(*args)
        finally:
            port._slots.release(held)
        refused.set()

    monkeypatch.setattr(port, "stop", stop_while_full)
    with monkeypatch.context() as patch:
        patch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)
        try:
            with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:foo"):
                _stop_one(app)
        finally:
            launches.release.set()
    assert refused.wait(_WAIT)

    actor = app._harnesses.actor
    _eventually(lambda: not app._harnesses.reconcile() and not actor._start_inflight, "the next stop")
    assert not launches.live()
    assert _stop_one(app)["ok"]
    assert app.handle("agent.start", start)["running"]


def test_stop_answers_in_time_when_the_first_step_is_not_handled(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
) -> None:
    launches = _Launches()
    lifecycle_host(launches.start)
    launches.release.set()
    assert app.handle("agent.start", _start(tmp_path))["running"]
    actor = app._harnesses.actor
    handle = actor._on_end_unfinished_starts
    free = threading.Event()

    def held(command: Any) -> None:
        free.wait(_WAIT)
        handle(command)

    monkeypatch.setattr(actor, "_on_end_unfinished_starts", held)
    monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)
    with ThreadPoolExecutor(1) as pool:
        stopped = pool.submit(_stop_one, app)
        try:
            refused = stopped.exception(_WAIT / 4)
        finally:
            free.set()

    assert isinstance(refused, DaemonRequestError)
    assert refused.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
    assert _stop_one(app)["removed"] == ["pi:foo"]
    assert launches.live() == 0
