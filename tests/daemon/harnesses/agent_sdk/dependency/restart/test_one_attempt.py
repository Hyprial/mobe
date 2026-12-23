"""A restored Agent that waited for its SDK is launched once, whoever asks (#2237)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.test_daemon_restart import _Waiting
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)


@pytest.fixture(name="waiting")
def _waiting(real_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Waiting]:
    rig = _Waiting(real_rig, monkeypatch)
    yield rig
    rig.close()


def test_the_member_reconcile_adds_no_attempt(
    waiting: _Waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[Any] = []

    def refuse(spec: Any) -> Any:
        attempts.append(spec)
        raise RuntimeError("credentials are missing")

    monkeypatch.setattr(waiting.launcher, "start", refuse)
    cell = waiting.restore()
    wait_until(lambda: waiting.member_failed(cell), timeout=30.0)
    waiting.downloaded.set()
    wait_until(lambda: (waiting.tick(), attempts)[1], timeout=30.0)
    until = time.monotonic() + 8.0
    while time.monotonic() < until:
        waiting.tick()
    assert len(attempts) == 1
    assert waiting.member_failed(cell)
    assert [row.status for row in _durable_rows(waiting.app)] == ["failed"]
    assert waiting.app._harnesses.drain_failed_events() == ("claude:foo",)
