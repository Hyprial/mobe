# Decision record (file header; no inline comments by repository rule):
# - The wake case uses the composed application and its real registry, store and
#   ``_wake_dormant_agent``.  Its second half leaves the marker in place and
#   shows that the message then does start the agent: the marker is what the
#   move has to clear.
"""A launch row that a move put back: how it is written and what starts it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app.state_persistence import StatePersistenceAuthority
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.runtime.ports import RemoveHarnessCommand
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.lifecycle.lifecycle.ports.support import _request
from tests.daemon.restore.test_restore_threshold_states import (
    HOUR_MS,
    _application,
    _close,
    _RestoreCapture,
)

ROW = HarnessLaunchSpec("claude", "writer", False, member="editor", session_ref="sess-1")


def test_put_back_writes_one_stopped_row_and_never_replaces_one(
    tmp_path: Path, actor_host
) -> None:
    path = tmp_path / "desired.json"
    authority = StatePersistenceAuthority(DesiredStateStore(path), actor_host=actor_host)
    desired = authority.desired
    sibling = replace(ROW, member="reviewer", session_ref="other")
    try:
        desired.upsert_harness(sibling)
        desired.upsert_harness(ROW)
        assert desired.put_back_stopped_harness(ROW) is False
        assert set(desired.load().harnesses) == {ROW, sibling}
        desired.remove_harness("claude", "writer", "editor")
        assert desired.put_back_stopped_harness(ROW) is True
        assert desired.put_back_stopped_harness(ROW) is False
        assert set(desired.load().harnesses) == {replace(ROW, status="stopped"), sibling}
    finally:
        assert authority.close()


def test_put_back_waits_for_a_removal_in_progress(tmp_path: Path) -> None:
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(ROW)
    request = _request(
        "stop", 0, RemoveHarnessCommand("stop", "claude", "writer", member="editor")
    )
    outcome, _replayed = store.apply_harness_lifecycle(request)
    before = store.load()
    assert before.harnesses == ()
    assert store.put_back_stopped_harness(ROW) is False
    assert store.load() == before
    store.complete_harness_lifecycle(request.attempt_token, outcome.resource_token)
    assert store.put_back_stopped_harness(ROW) is True
    assert store.load().harnesses == (replace(ROW, status="stopped"),)


@pytest.mark.parametrize("status", ["running", "failed", "stopped"])
def test_a_row_is_put_back_stopped_whatever_it_was(tmp_path: Path, status: str) -> None:
    store = DesiredStateStore(tmp_path / "desired.json")
    assert store.put_back_stopped_harness(replace(ROW, status=status)) is True
    state = store.load()
    assert state.harnesses == (replace(ROW, status="stopped"),)
    (resource,) = state.lifecycle_resources
    assert resource.active and resource.payload["status"] == "stopped"


@pytest.mark.parametrize("marker_cleared", [True, False])
def test_a_message_starts_a_put_back_agent_only_through_an_old_marker(
    tmp_path: Path, marker_cleared: bool
) -> None:
    now_ms = 2_000_000_000_000
    app = _application(tmp_path, created_at_ms=now_ms - 17 * HOUR_MS, now_ms=now_ms)
    capture = _RestoreCapture()
    app._harnesses = capture
    app._restore_now_ms = lambda: now_ms
    try:
        app._restore_harnesses()
        assert app.agents.projection("worker").restore_disposition is not None
        (spec,) = app.desired_state.load().harnesses
        if marker_cleared:
            source_ops._clear_restore_marker(app, "worker")
        app.desired_state.remove_harness(spec.harness, spec.name)
        assert app._teleport_put_back(spec) is True
        assert app.desired_state.load().harnesses[0].status == "stopped"
        woken = app._wake_dormant_agent("worker", reason="pending-work")
        assert woken is not marker_cleared
        assert len(capture.started) == (0 if marker_cleared else 1)
    finally:
        _close(app)
