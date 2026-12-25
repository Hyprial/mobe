"""A member row that has no resource token still takes the document's model before its program starts.

The write, and putting the row back after a failed start, happen only while the row still reads as it was read
(``member_rows/saved.py``): a row the user removed in between is not written back.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.cells.member_rows.saved import save_as_running
from mobe.core.app.composition.cells.reconcile import AppMemberEffectPort
from mobe.core.domain.cells.reconcile.effects import DictLocalMemberFacts, ReconcileMemberKey
from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore
from mobe.core.runtime.ports.lifecycle.receipts import StoredLifecycleReceipt
from mobe.kernel import HarnessLaunchSpec, MutationProvenance, StateDatabase
from tests.daemon.cells.reconcile.startup.test_startup_adopt import (
    _AgentDirectory,
    _ensure_intent,
    _RecordingHarnessPort,
    _worker,
)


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


def test_a_row_removed_between_the_read_and_the_write_is_not_written_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.app.terminals import members

    worker = _worker()
    program = tmp_path / "claude"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    state_db = StateDatabase(tmp_path / "state.sqlite3")
    desired = DesiredStateStore(tmp_path / "desired-state.json", state_db=state_db)
    desired.save(DesiredState(harnesses=(HarnessLaunchSpec(
        harness="claude", name="worker", cwd=str(tmp_path), command=(str(program),), model="sonnet", status="stopped"),)))
    row, = desired.load().harnesses
    read_token = members.launch_resource_token
    reads: list[str | None] = []

    def removed_after_the_read(state: Any, found: Any) -> Any:
        token = read_token(state, found)
        reads.append(token)
        desired.remove_harness(row.harness, row.name, row.member)
        return token

    monkeypatch.setattr(members, "launch_resource_token", removed_after_the_read)
    harnesses = _RecordingHarnessPort()
    app = SimpleNamespace(
        _harnesses=harnesses, agents=_AgentDirectory(worker), desired_state=desired, state_db=None)
    port = AppMemberEffectPort(app, facts_port=DictLocalMemberFacts({}))
    intent = _ensure_intent(worker)
    intent = replace(
        intent, fence=replace(intent.fence, member="worker"),
        spec=replace(intent.spec, key=ReconcileMemberKey(worker.agent_id, "worker"), command=(str(program),)))
    try:
        completion = port._execute_ensure(intent, harnesses, "worker")
    finally:
        port.close()

    assert reads == [None], (completion.succeeded, completion.error_code, completion.error_detail)
    assert desired.load().harnesses == ()
    assert harnesses.starts == []
    assert completion.error_code == "MEMBER_CHANGED"


def test_the_model_is_written_and_a_failed_start_puts_the_row_back(tmp_path: Path) -> None:
    app, desired, row = _rig(tmp_path)

    undo = save_as_running(app, _INTENT, row, _LAUNCH)

    assert desired.load().harnesses == (replace(row, status="running", model="opus"),)
    undo()
    assert desired.load().harnesses == (row,)
    assert desired.load().lifecycle_resources == ()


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


def test_a_running_row_with_nothing_to_change_still_gets_a_record_for_its_program(tmp_path: Path) -> None:
    app, desired, row = _rig(tmp_path)
    running = replace(row, status="running", model="opus")
    desired.save(DesiredState(harnesses=(running,)))

    undo = save_as_running(app, _INTENT, running, _LAUNCH)

    assert desired.load().harnesses == (running,)
    assert [item.active for item in desired.load().lifecycle_resources] == [True]
    undo()
    assert desired.load().harnesses == (running,)
    assert desired.load().lifecycle_resources == ()


def test_a_running_row_with_an_unfinished_operation_and_no_record_does_not_start(tmp_path: Path) -> None:
    app, desired, row = _rig(tmp_path)
    running = replace(row, status="running", model="opus")
    receipt = StoredLifecycleReceipt(
        domain="harness", attempt_token="attempt", operation_id="operation", resource_key="harness:claude:helper",
        expected_resource_token=None, provenance=MutationProvenance(False, False, "a-token"), completed=False)
    desired.save(DesiredState(harnesses=(running,), lifecycle_receipts=(receipt,)))
    before = desired.load()

    assert save_as_running(app, _INTENT, running, _LAUNCH) is None
    assert desired.load() == before


def test_expecting_no_record_writes_nothing_over_a_row_that_has_one(tmp_path: Path) -> None:
    _app, desired, row = _rig(tmp_path)
    desired.upsert_harness(row)
    before = desired.load()
    assert [item.active for item in before.lifecycle_resources] == [True]

    written = desired.replace_harness_if_unchanged(row, None, replace(row, status="running", model="opus"))

    assert written is None
    assert desired.load() == before


@pytest.mark.parametrize("completed", [False, True])
def test_an_unfinished_operation_on_a_row_without_a_record_refuses_the_write(tmp_path: Path, completed: bool) -> None:
    _app, desired, row = _rig(tmp_path)
    receipt = StoredLifecycleReceipt(
        domain="harness", attempt_token="attempt", operation_id="operation", resource_key="harness:claude:helper",
        expected_resource_token=None, provenance=MutationProvenance(False, False, "a-token"), completed=completed)
    desired.save(replace(desired.load(), lifecycle_receipts=(receipt,)))
    before = desired.load()
    assert before.lifecycle_receipts == (receipt,) and not before.lifecycle_resources

    written = desired.replace_harness_if_unchanged(row, None, replace(row, status="running"))

    assert (written is not None) is completed
    assert completed or desired.load() == before


def test_a_state_that_cannot_be_read_is_not_taken_to_hold_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, desired, row = _rig(tmp_path)
    before = desired.load()

    def unreadable() -> Any:
        raise OSError("cannot read")

    with monkeypatch.context() as broken:
        broken.setattr(desired, "load", unreadable)
        with pytest.raises(OSError):
            save_as_running(app, _INTENT, row, _LAUNCH)

    assert desired.load() == before
