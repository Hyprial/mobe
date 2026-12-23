"""A start that waited for the SDK still has the operation deadline (#2237).

Production lifecycle coordinator and harness actor with one tenth of the
production limits: a start timer of 6 s, so a wait of 5 s, and a deadline of 7 s.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyPending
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


class _SlowDependency:
    """Becomes ready a little before the longest wait ends."""

    def __init__(self, launcher: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.waits: list[float] = []
        self._ready = threading.Event()
        self.timer = threading.Timer(_READY_AFTER, self._ready.set)
        monkeypatch.setattr(launcher, "prepare_start", self._prepare, raising=False)

    def _prepare(self, _spec: Any, wait_seconds: float, _before_download: Any) -> bool:
        self.waits.append(wait_seconds)
        if self._ready.wait(wait_seconds):
            return True
        raise AgentSdkDependencyPending("still downloading")


@pytest.fixture(name="limited")
def _limited(real_rig: Any, monkeypatch: pytest.MonkeyPatch):
    app, launcher = real_rig
    monkeypatch.setattr(app._harnesses.actor, "_start_timeout_seconds", _START_TIMEOUT)
    effects = app._lifecycle_manager._effects_engine
    monkeypatch.setattr(effects, "_operation_deadline", _DEADLINE)
    monkeypatch.setattr(effects, "_completion_timeout", 0.2)
    dependency = _SlowDependency(launcher, monkeypatch)
    dependency.timer.start()
    yield app, launcher, dependency
    dependency.timer.cancel()


def test_a_start_that_waited_almost_to_the_limit_succeeds_in_time(limited: Any) -> None:
    app, launcher, dependency = limited
    begun = time.monotonic()
    _start(app)

    assert _READY_AFTER <= time.monotonic() - begun < _DEADLINE
    assert dependency.waits == [pytest.approx(_WAIT)]
    assert len(launcher.launches) == 1
    assert [row.running for row in _rows(app, "foo")] == [True]
    _manager_healthy(app)


def test_a_slow_launch_after_the_wait_fails_at_the_deadline_and_leaves_nothing(
    limited: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, launcher, dependency = limited
    launch = launcher.start
    launch_seconds = _DEADLINE - _READY_AFTER + 1.0

    def slow(spec: Any) -> Any:
        time.sleep(launch_seconds)
        return launch(spec)

    monkeypatch.setattr(launcher, "start", slow)
    begun = time.monotonic()
    with pytest.raises(DaemonRequestError) as failure:
        _start(app)

    assert _DEADLINE <= time.monotonic() - begun < _DEADLINE + 4.0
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
