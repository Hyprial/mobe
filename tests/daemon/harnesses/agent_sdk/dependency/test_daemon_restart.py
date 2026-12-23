"""A daemon restart whose Agent has to wait for the SDK download (#2237).

Production lifecycle coordinator, boot restore and member reconcile together:
the Agent keeps its launch intent while it waits, comes up by itself, and its
cell member leaves the failed state without an operator start.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from mobe.cli.commands.daemon.top import _top_state_label
from mobe.core.app.runtime import ReconcileSummary
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyPending
from tests.daemon.application.actors.harness_args_lifecycle.test_own_member_restore import (
    _settled,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _digest,
    _member,
    _rows,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _manager_healthy,
    _shut_down,
    _started_with_template,
    _template_rules,
    real_rig as real_rig,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

_PENDING = "正在下载依赖 claude-agent-sdk 1.2.3，完成后自动启动"


def test_agent_waiting_for_its_sdk_after_a_restart_comes_up_by_itself(
    real_rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _launcher = real_rig
    _started_with_template(app)
    booted, relauncher, close = _boot(_shut_down(app), monkeypatch)
    downloaded = threading.Event()

    def prepare_start(_spec: Any, wait_seconds: float) -> bool:
        if downloaded.wait(min(wait_seconds, 0.1)):
            return wait_seconds > 0
        raise AgentSdkDependencyPending(_PENDING)

    monkeypatch.setattr(relauncher, "prepare_start", prepare_start, raising=False)

    def tick() -> None:
        booted._harnesses.reconcile()
        outcome = ReconcileSummary(
            harness_restarts=0, inbox_results=0,
            harness_readiness=booted._harnesses.drain_readiness_reports()
        )
        booted._record_maintenance_outcome(time.monotonic(), outcome, (), 0, ())

    try:
        booted._restore_harnesses()
        cell = _cell(booted, "foo")[2]
        wait_until(
            lambda: (member := _member(booted, cell.cell_id)) is not None
            and member.phase is ReconcileMemberPhase.FAILED,
            timeout=30.0,
        )
        assert _PENDING in _member(booted, cell.cell_id).last_error
        [row] = _rows(booted, "foo")
        assert (row.running, row.state) == (False, "retrying")
        assert row.error == _PENDING
        [connector] = booted.handle("ps", {})["connectors"]
        assert (connector["state"], connector["error"]) == ("retrying", _PENDING)
        [top] = booted.handle("top.snapshot", {})["actors"]
        assert _top_state_label(top, 0) == f"× stopped: {_PENDING}"
        [listed] = booted.handle("agent.list", {})["agents"]
        assert listed["startupFailure"]["message"] == (
            "正在下载依赖 claude-agent-sdk，完成后自动启动；进度见 mobe agent top"
        )
        assert [item.status for item in _durable_rows(booted)] == ["running"]
        assert relauncher.launches == []

        downloaded.set()
        expected = _digest(*_template_rules())

        def recovered() -> bool:
            tick()
            return _settled(booted, cell.cell_id, expected)

        wait_until(recovered, timeout=30.0)
        assert len(relauncher.launches) == 1
        assert [item.status for item in _durable_rows(booted)] == ["running"]
        assert booted._harnesses.drain_failed_events() == ()
        _manager_healthy(booted)
    finally:
        close()
