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
from mobe.core.app.terminals.move_fence import AgentMoving
from mobe.core.engine.teleport.source import TeleportRunError
from mobe.core.engine.teleport.wiring import source_ops
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.kernel import HarnessLaunchSpec

from ...source.fakes import TARGET_NODE
from ..support import running_member
from ..test_source_refusal import _service

RUNNING = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1")
BEFORE = HarnessLaunchSpec("pi", "w1", False, session_ref="sess-0", status="stopped")
EMPTY = replace(BEFORE, session_ref=None)
BINDING = {"bindingRef": "source", "bindingRevision": 1}
START_CLAUDE = "`mobe agent start claude --name w1 --resume sess-1`"
START_PI = "`mobe agent start pi --name w1 --resume sess-0`"
DROPS = "`mobe agent stop claude:w1` or `mobe agent stop pi:w1`"
END_FIRST = "First end the agent in its own terminal"
DELETED = "the other conversations named here are deleted from this machine"


def _advice(service: Any) -> str:
    with pytest.raises(TeleportRunError) as caught:
        service.run("w1", to=TARGET_NODE)
    return caught.value.message


def test_the_running_launch_moves_and_the_stopped_row_goes_with_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(EMPTY)
    service, _link = _service(app, monkeypatch)
    assert service.run("w1", to=TARGET_NODE)["ok"] is True
    assert app.removed == [RUNNING]
    assert app.kinds == [
        LifecycleKind.DEACTIVATE, LifecycleKind.DEACTIVATE, LifecycleKind.REMOVE,
    ]
    assert app.desired_state.load().harnesses == ()


def test_a_stopped_launch_with_a_conversation_refuses_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(BEFORE)
    service, link = _service(app, monkeypatch)
    advice = _advice(service)
    assert END_FIRST in advice
    assert DROPS in advice and f"{START_CLAUDE} or {START_PI}" in advice
    assert app.kinds == [] and link.events == []
    assert world.programs[101].killed is False
    left = {row.session_ref for row in app.desired_state.load().harnesses}
    assert left == {"sess-1", "sess-0"}


def test_a_conversation_recorded_during_the_move_keeps_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(EMPTY)
    home = Path(app._agent_registry.home_receipt("w1").path)
    app.before_stop = lambda: app.desired_state.upsert_harness(BEFORE)
    service, _link = _service(app, monkeypatch)
    with pytest.raises(TeleportRunError) as caught:
        service.run("w1", to=TARGET_NODE)
    assert caught.value.code == "TELEPORT_SOURCE_CLEANUP_FAILED"
    assert app.kinds == [LifecycleKind.DEACTIVATE] and app.removed == []
    assert app.desired_state.load().harnesses == (BEFORE,) and home.is_dir()
    with pytest.raises(AgentMoving, match="look at the other machine first"):
        with app._teleport_fence().starting(app, RUNNING):
            pass


@pytest.mark.parametrize("status", ["running", "failed"])
def test_two_active_launches_are_refused_with_both_conversations_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(replace(BEFORE, status=status))
    service, _link = _service(app, monkeypatch)
    advice = _advice(service)
    assert DROPS in advice and f"{START_CLAUDE} or {START_PI}" in advice
    assert advice.index("keep this text") < advice.index("mobe agent stop")
    assert "`mobe agent stop w1`" not in advice
    assert app.kinds == []


def test_only_stopped_rows_without_a_conversation_are_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    for row in (
        EMPTY,
        HarnessLaunchSpec("codex", "w1", False),
        HarnessLaunchSpec("agy", "w1", False, status="failed"),
        HarnessLaunchSpec("codex", "w2", False, session_ref="sess-2", status="stopped"),
    ):
        app.desired_state.upsert_harness(row)
    assert source_ops.droppable_beside(app, RUNNING) == [EMPTY]
    app.desired_state.upsert_harness(HarnessLaunchSpec("codex", "w1", False, session_ref="sess-3"))
    with pytest.raises(RuntimeError, match="--resume sess-3"):
        source_ops.droppable_beside(app, RUNNING)


def test_following_the_advice_moves_the_agent_with_its_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.upsert_harness(BEFORE)
    app.desired_state.mark_harness_stopped("claude", "w1")
    service, _link = _service(app, monkeypatch)
    advice = _advice(service)
    assert END_FIRST not in advice
    assert DROPS in advice and f"{START_CLAUDE} or {START_PI}" in advice
    app.desired_state.remove_harness("pi", "w1")
    (kept,) = app.desired_state.load().harnesses
    assert kept.session_ref == "sess-1"
    app.desired_state.upsert_harness(RUNNING)
    assert service.run("w1", to=TARGET_NODE, dry_run=True)["ok"] is True


def test_the_advice_claims_a_deletion_only_where_the_move_deletes() -> None:
    bound = replace(BEFORE, model="group/work", model_binding=BINDING)
    advice = source_ops.AmbiguousLaunch("two", (RUNNING, bound)).advice("w1")
    assert "Only the conversation of the agent that is started moves." in advice
    assert f"{DELETED}: sess-0 (pi), except the one that moves." in advice
    assert "Copy them first" in advice
    unbound = source_ops.AmbiguousLaunch("two", (RUNNING, BEFORE)).advice("w1")
    assert "Only the conversation of the agent that is started moves." in unbound
    assert DELETED not in unbound


def test_launches_that_cannot_be_dropped_one_by_one_get_no_stop_command() -> None:
    rows = (RUNNING, replace(RUNNING, member="editor", session_ref="sess-2"))
    advice = source_ops.AmbiguousLaunch("two", rows).advice("w1")
    assert "cannot be moved now" in advice and "mobe agent stop" not in advice
    assert "sess-1" in advice and "sess-2" in advice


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
