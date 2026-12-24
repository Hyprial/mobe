# Decision record (file header; no inline comments by repository rule):
# - A terminal agent moves only with exactly one launch row.  The cases add the
#   second row before the move, after the preflight, and after the stop.
"""An agent with more than one launch does not move and loses nothing."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.app.terminals.move_fence import AgentMoving
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.kernel import HarnessLaunchSpec

from ...source.fakes import TARGET_NODE
from ..support import running_member
from ..test_source_refusal import _asked, _refused, _service

RUNNING = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1")
BEFORE = HarnessLaunchSpec("pi", "w1", False, session_ref="sess-0", status="stopped")
EMPTY = replace(BEFORE, session_ref=None)
CANNOT = (
    "A move carries one and could delete the others, so this agent cannot be moved now."
)


@pytest.mark.parametrize(
    "second",
    [
        BEFORE,
        EMPTY,
        replace(BEFORE, status="running"),
        replace(BEFORE, headless=True),
        HarnessLaunchSpec("agy", "w1", False, status="failed"),
        replace(RUNNING, member="editor", session_ref="sess-2", status="stopped"),
    ],
)
def test_a_second_launch_of_any_kind_refuses_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: HarnessLaunchSpec
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(second)
    service, link = _service(app, monkeypatch)
    message = _refused(service).message
    assert "claude (session sess-1)" in message and message.endswith(CANNOT)
    assert f"{second.harness} (session {second.session_ref or 'not recorded'})" in message
    assert "`" not in message
    assert app.kinds == [] and _asked(link) == []
    assert world.programs[101].killed is False
    app.desired_state.remove_harness(second.harness, "w1", second.member)
    assert service.run("w1", to=TARGET_NODE)["ok"] is True


@pytest.mark.parametrize("second", [BEFORE, EMPTY])
def test_a_launch_that_appears_after_the_preflight_refuses_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: HarnessLaunchSpec
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    service, link = _service(app, monkeypatch)
    link.gate = lambda _request: app.desired_state.upsert_harness(second)
    error = _refused(service)
    assert error.code == "TELEPORT_SOURCE_NOT_QUIESCED" and CANNOT in error.message
    assert app.kinds == [] and app.marker_cleared == []
    assert world.programs[101].killed is False
    assert app._teleport_fence()._moves == {}


@pytest.mark.parametrize("second", [BEFORE, EMPTY])
def test_a_launch_that_appears_after_the_stop_keeps_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: HarnessLaunchSpec
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    home = Path(app._agent_registry.home_receipt("w1").path)
    app.before_stop = lambda: app.desired_state.upsert_harness(second)
    service, _link = _service(app, monkeypatch)
    assert _refused(service).code == "TELEPORT_SOURCE_CLEANUP_FAILED"
    assert app.kinds == [LifecycleKind.DEACTIVATE] and app.removed == []
    assert app.desired_state.load().harnesses == (second,) and home.is_dir()
    with pytest.raises(AgentMoving, match="look at the other machine first"):
        with app._teleport_fence().starting(app, RUNNING):
            pass


@pytest.mark.parametrize(("switch", "headless"), [(False, False), (False, True), (True, True)])
def test_switch_off_or_a_headless_agent_is_refused_as_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: bool, headless: bool
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", switch)
    rows = tuple(replace(row, headless=headless) for row in (RUNNING, BEFORE))
    with pytest.raises(source_ops.AdmissionRefusal) as caught:
        source_ops.resolve_source_target(DesiredState(harnesses=rows), name="w1")
    assert str(caught.value) == (
        "more than one managed harness named 'w1'; pass --harness to disambiguate"
    )
    for row in rows:
        app.desired_state.upsert_harness(row)
    service, _link = _service(app, monkeypatch)
    assert _refused(service).message == (
        "agent 'w1' runs no managed headless worker on this node; start it first"
    )


def test_a_headless_agent_is_still_resolved_beside_a_later_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    headless: Any = replace(RUNNING, headless=True)
    state = DesiredState(harnesses=(headless, BEFORE))
    target = source_ops.resolve_source_target(state, name="w1", harness="claude")
    assert target.spec == headless
