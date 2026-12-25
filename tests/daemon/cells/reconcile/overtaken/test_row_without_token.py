"""A member row that has no resource token still takes the document's model before its program starts.

Such a row holds no start that a write could make stale (``member_rows/saved.py``). A start that fails puts it back,
but only while it still reads as written.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells.member_rows.saved import save_as_running
from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore
from mobe.kernel import HarnessLaunchSpec, StateDatabase


def _rig(tmp_path: Path) -> tuple[Any, Any, Any]:
    state_db = StateDatabase(tmp_path / "state.sqlite3")
    desired = DesiredStateStore(tmp_path / "desired-state.json", state_db=state_db)
    desired.save(DesiredState(harnesses=(HarnessLaunchSpec(
        harness="claude", name="foo", member="helper", cwd=str(tmp_path), model="sonnet", status="stopped"),)))
    row, = desired.load().harnesses
    assert not desired.load().lifecycle_resources
    agents = SimpleNamespace(by_agent_id=lambda _: SimpleNamespace(actor="foo", uri="agent:op:n:a.one", agent_id="a.one"))
    return SimpleNamespace(desired_state=desired, agents=agents), desired, row


_INTENT = SimpleNamespace(agent_id="a.one", fence=SimpleNamespace(member="helper", cell_id="c"))
_LAUNCH = SimpleNamespace(harness="claude", model="opus", model_binding=None)


def test_the_model_is_written_and_a_failed_start_puts_the_row_back(tmp_path: Path) -> None:
    app, desired, row = _rig(tmp_path)

    undo = save_as_running(app, _INTENT, row, _LAUNCH)

    assert desired.load().harnesses == (replace(row, status="running", model="opus"),)
    undo()
    assert desired.load().harnesses == (row,)


@pytest.mark.parametrize("meanwhile", ["changed", "removed"])
def test_a_row_the_user_touched_is_not_put_back(tmp_path: Path, meanwhile: str) -> None:
    app, desired, row = _rig(tmp_path)
    undo = save_as_running(app, _INTENT, row, _LAUNCH)
    if meanwhile == "changed":
        desired.upsert_harness(replace(row, status="running", model="haiku"))
    else:
        desired.remove_harness(row.harness, row.name, row.member)
    left = desired.load().harnesses

    undo()

    assert desired.load().harnesses == left
