"""A start that waited for the SDK still has the operation deadline (#2237).

The real lifecycle and harness actors use scaled limits: a start timer of
6 s, an SDK wait of 5 s, and an operation deadline of 7 s. Only the lifecycle
effect workers' clock is controlled. The slow launch waits for the actor's
failure fence so a late process cannot win because of test scheduling.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.lifecycle import lifecycle_coordinator
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _rows,
    _start,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _durable_rows,
)
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

_START_TIMEOUT = 6.0
_WAIT = 5.0
_DEADLINE = 7.0
_READY_AFTER = 4.5


class _Preparation:
    """Advance operation time once the dependency or launch is reached."""

    def __init__(self, workers: tuple[threading.Thread, ...]) -> None:
        self.waits: list[float] = []
        self.elapsed = 0.0
        self._workers = workers

    def monotonic(self) -> float:
        if threading.current_thread() in self._workers:
            return self.elapsed
        return time.monotonic()

    def prepare(self, _spec: Any, wait_seconds: float, _before_download: Any) -> bool:
        self.waits.append(wait_seconds)
        self.elapsed = _READY_AFTER
        return True


@pytest.fixture(name="limited")
def _limited(real_rig: Any, monkeypatch: pytest.MonkeyPatch):
    app, launcher = real_rig
    monkeypatch.setattr(app._harnesses.actor, "_start_timeout_seconds", _START_TIMEOUT)
    manager = app._lifecycle_manager
    effects = manager._effects_engine
    monkeypatch.setattr(effects, "_operation_deadline", _DEADLINE)
    monkeypatch.setattr(effects, "_completion_timeout", 0.2)
    dependency = _Preparation(manager._workers)
    monkeypatch.setattr(
        lifecycle_coordinator, "time",
        SimpleNamespace(monotonic=dependency.monotonic, monotonic_ns=time.monotonic_ns, sleep=time.sleep),
    )
    monkeypatch.setattr(launcher, "prepare_start", dependency.prepare, raising=False)
    return app, launcher, dependency


def test_a_start_that_waited_almost_to_the_limit_succeeds_in_time(limited: Any) -> None:
    app, launcher, dependency = limited
    begun = dependency.elapsed
    _start(app)

    assert _READY_AFTER <= dependency.elapsed - begun < _DEADLINE
    assert dependency.waits == [pytest.approx(_WAIT)]
    assert len(launcher.launches) == 1
    assert [row.running for row in _rows(app, "foo")] == [True]
    _manager_healthy(app)


def test_a_slow_launch_after_the_wait_fails_at_the_deadline_and_leaves_nothing(
    limited: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher, dependency = limited
    launch = launcher.start
    actor = app._harnesses.actor
    install_fence = actor._fence_failed_ensure
    fenced = threading.Event()

    def fence(command: Any, request: Any, provenance: Any, code: str, detail: str) -> None:
        install_fence(command, request, provenance, code, detail)
        if code == ipc_errors.LIFECYCLE_OPERATION_TIMEOUT:
            fenced.set()

    def slow(spec: Any) -> Any:
        dependency.elapsed += _DEADLINE - _READY_AFTER + 1.0
        assert fenced.wait(timeout=_START_TIMEOUT), "deadline did not fence the launch"
        return launch(spec)

    monkeypatch.setattr(actor, "_fence_failed_ensure", fence)
    monkeypatch.setattr(launcher, "start", slow)
    begun = dependency.elapsed
    with pytest.raises(DaemonRequestError) as failure:
        _start(app)

    assert _DEADLINE <= dependency.elapsed - begun < _DEADLINE + 4.0
    assert failure.value.code == ipc_errors.LIFECYCLE_OPERATION_TIMEOUT
    for _ in range(30):
        app._harnesses.reconcile()
        time.sleep(0.1)
    assert dependency.waits == [pytest.approx(_WAIT)]
    [(_spec, _options, process)] = launcher.launches
    assert not process.running
    assert _rows(app, "foo") == []
    assert _durable_rows(app) == []
    _manager_healthy(app)
