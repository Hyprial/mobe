# Decision record (file header; no inline comments by repository rule):
# - A handover leaves the previous launch as a stopped row.  These cases say
#   which row a move takes, what happens to the other one, and what the user is
#   told when no single row can be taken.
"""Which launch of an agent moves when more than one row carries its name."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.engine.teleport.source import TeleportRunError
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.kernel import HarnessLaunchSpec

from ...source.fakes import TARGET_NODE
from ..support import running_member
from ..test_source_refusal import _service

RUNNING = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1")
BEFORE = HarnessLaunchSpec("pi", "w1", False, session_ref="sess-0", status="stopped")
START_CLAUDE = "`mobe agent start claude --name w1 --resume sess-1`"
START_PI = "`mobe agent start pi --name w1 --resume sess-0`"


def _advice(service: Any) -> str:
    with pytest.raises(TeleportRunError) as caught:
        service.run("w1", to=TARGET_NODE)
    return caught.value.message


def test_the_running_launch_moves_and_the_stopped_row_goes_with_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(BEFORE)
    service, _link = _service(app, monkeypatch)
    assert service.run("w1", to=TARGET_NODE)["ok"] is True
    assert app.removed == [RUNNING]
    assert app.kinds == [
        LifecycleKind.DEACTIVATE, LifecycleKind.DEACTIVATE, LifecycleKind.REMOVE,
    ]
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("status", ["running", "failed"])
def test_two_active_launches_are_refused_with_both_conversations_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(replace(BEFORE, status=status))
    service, _link = _service(app, monkeypatch)
    advice = _advice(service)
    assert "stop them with `mobe agent stop w1`" in advice
    assert f"{START_CLAUDE} or {START_PI}" in advice
    assert advice.index("keep this text") < advice.index("mobe agent stop")
    assert app.kinds == []


def test_only_stopped_rows_beside_the_moved_launch_are_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    for row in (
        BEFORE,
        HarnessLaunchSpec("codex", "w1", False),
        HarnessLaunchSpec("agy", "w1", False, status="failed"),
        HarnessLaunchSpec("codex", "w2", False, status="stopped"),
    ):
        app.desired_state.upsert_harness(row)
    assert source_ops.stopped_beside(app, RUNNING) == [BEFORE]
    app.desired_state.mark_harness_stopped("claude", "w1")
    assert source_ops.stopped_beside(app, RUNNING) == [BEFORE]


def test_following_the_advice_for_stopped_launches_deletes_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(BEFORE)
    app.desired_state.mark_harness_stopped("claude", "w1")
    service, _link = _service(app, monkeypatch)
    advice = _advice(service)
    assert "mobe agent stop" not in advice
    assert f"{START_CLAUDE} or {START_PI}" in advice
    app.desired_state.upsert_harness(RUNNING)
    assert service.run("w1", to=TARGET_NODE, dry_run=True)["ok"] is True


def test_advice_names_the_member_and_the_mode_of_a_launch() -> None:
    rows = (replace(RUNNING, member="editor"), replace(BEFORE, headless=True, session_ref=None))
    advice = source_ops.AmbiguousLaunch("two", rows).advice("w1")
    assert "`mobe agent start claude --name w1 --member editor --resume sess-1`" in advice
    assert "`mobe agent start pi --name w1 --headless`" in advice


@pytest.mark.parametrize(("switch", "headless"), [(False, False), (False, True), (True, True)])
def test_switch_off_or_a_headless_agent_is_refused_as_today(
    monkeypatch: pytest.MonkeyPatch, switch: bool, headless: bool
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", switch)
    state = DesiredState(harnesses=(replace(RUNNING, headless=headless), BEFORE))
    with pytest.raises(source_ops.AmbiguousLaunch) as caught:
        source_ops.resolve_source_target(state, name="w1")
    assert str(caught.value) == (
        "more than one managed harness named 'w1'; pass --harness to disambiguate"
    )
