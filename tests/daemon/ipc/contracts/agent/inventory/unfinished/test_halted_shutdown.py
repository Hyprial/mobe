"""The daemon's stop starts no Agent process, from its first step on (#2580).

The harness domain closes only after other steps that may each wait seconds.
Here one of those steps is slow, and a launch fails in the middle of it: before
the fix the retry or the restart then launched a new process.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.harnesses.actors.authority.support import _Process

_WAIT = 20.0
_SLOW_STEP = 2.0


class _Launches:
    """The first ``good`` launches succeed; later ones fail once released."""

    def __init__(self, good: int) -> None:
        self.good = good
        self.starts = 0
        self.processes: list[_Process] = []
        self.entered = threading.Event()
        self.release = threading.Event()

    def start(self, _spec: Any) -> _Process:
        self.starts += 1
        if self.starts <= self.good:
            process = _Process()
            self.processes.append(process)
            return process
        self.entered.set()
        assert self.release.wait(_WAIT)
        raise RuntimeError("the worker cannot start")


def _close_with_a_slow_step(app: Any, launches: _Launches, monkeypatch: Any) -> list[str]:
    close_clients = app._close_ipc_clients
    saved: list[str] = []

    def slow() -> Any:
        launches.release.set()
        deadline = time.monotonic() + _SLOW_STEP
        while time.monotonic() < deadline:
            app._harnesses.reconcile()
            time.sleep(0.05)
        saved.extend(row.status for row in app.desired_state.load().harnesses)
        return close_clients()

    monkeypatch.setattr(app, "_close_ipc_clients", slow)
    app._close()
    return saved


def test_a_failing_first_start_is_not_retried(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
) -> None:
    launches = _Launches(good=0)
    lifecycle_host(launches.start)
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(
            app.handle, "agent.start", {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
        )
        assert launches.entered.wait(_WAIT)

        saved = _close_with_a_slow_step(app, launches, monkeypatch)

        assert launches.starts == 1
        assert saved == []
        with pytest.raises(DaemonRequestError):
            started.result(_WAIT)


def test_a_crashed_agent_is_not_restarted_and_stays_saved_as_running(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
) -> None:
    launches = _Launches(good=1)
    lifecycle_host(launches.start)
    start = {"name": "foo", "harness": "pi", "cwd": str(tmp_path)}
    assert app.handle("agent.start", start)["running"]
    launches.processes[0].running = False
    deadline = time.monotonic() + _WAIT
    while not launches.entered.is_set():
        assert time.monotonic() < deadline, "the restart never began"
        app._harnesses.reconcile()
        time.sleep(0.02)

    saved = _close_with_a_slow_step(app, launches, monkeypatch)

    assert launches.starts == 2
    assert saved == ["running"]
