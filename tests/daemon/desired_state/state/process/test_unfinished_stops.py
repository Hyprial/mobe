"""An Agent that was being stopped for good when the old daemon died counts as stopped after the update.

The old stop removed the saved row only when it ended the program. A daemon that died earlier left the row, which would
otherwise become a terminal that ended by itself, and a message would start it again. The journal row says
what was meant: only ``lifecycle-down:`` without ``keepIntent`` ends in a stopped Agent. Most of these come from the
user; the daemon sends some too, for example for a member taken out of its document. When the journal is not clear, the
row stays. Rows are written with SQL in the shape the old releases wrote.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.app.lifecycle_manager import _LifecycleStore
from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore
from mobe.kernel import StateDatabase

STOP = "lifecycle-down:1"
DAMAGED = {
    "not-json": b'{"kind": "deactivate"', "not-utf8": b'{"kind": "\xff"}', "not-an-object": b"[]", "nested": b"[" * 200_000,
    "no-kind": json.dumps({"target": {"harness": {"provider": "claude", "name": "a"}}}).encode(),
    "no-target": json.dumps({"kind": "deactivate"}).encode(),
    "no-name": json.dumps({"kind": "deactivate", "target": {"harness": {"provider": "claude"}}}).encode(),
}


def _request(kind: str = "deactivate", harness: str = "claude", name: str = "a", member: str | None = None,
             old: dict | None = None, **target: object) -> bytes:
    launch = {"provider": harness, "name": name, "headless": True, "args": [], "ownership": "managed", **(old or {})}
    if member is not None:
        launch["member"] = member
    route = {"route_id": name, "liveliness_key": f"live/{name}", "inbox_key": f"inbox/{name}", "advertise": True}
    return json.dumps({"operationId": "x", "kind": kind, "source": None, "target": {
        "agentName": name, "actor": f"agent:{name}", "harness": launch, "route": route, "session": None, **target,
    }}).encode()


def _saved(tmp_path: Path, rows: tuple[tuple[str, str, str], ...], *journal: tuple[str, bytes, str]) -> Path:
    path, database = tmp_path / "desired-state.json", tmp_path / "lifecycle-operations.sqlite3"
    DesiredStateStore(path).save(DesiredState())
    _LifecycleStore(StateDatabase(database)).close()
    with closing(sqlite3.connect(database)) as db, db:
        for harness, name, member in rows:
            db.execute(
                "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, session_ref, status) "
                "VALUES(?, ?, ?, 1, '[]', 'managed', 'old-session', 'running')", (harness, name, member))
        for operation_id, request, state in journal:
            db.execute(
                "INSERT INTO lifecycle_operations(operation_id, request_digest, request_json, state, updated_at) "
                "VALUES(?, 'digest', CAST(? AS TEXT), ?, 1.0)", (operation_id, request, state))
    return path


def _left(path: Path) -> set[tuple[str, str]]:
    first = {(row.harness, row.member) for row in DesiredStateStore(path).load().harnesses}
    rows = DesiredStateStore(path).load().harnesses
    assert {(row.harness, row.member) for row in rows} == first
    assert all(row.status == "stopped" and not row.headless for row in rows)
    return first


ONE = (("claude", "a", "a"),)


@pytest.mark.parametrize("state", ["running", "compensating"])
@pytest.mark.parametrize("old", [
    pytest.param({}, id="plain"), pytest.param({"executionRuntime": {"version": 1}}, id="cannot-be-read-any-more"),
])
def test_an_unfinished_lasting_stop_removes_the_row(tmp_path: Path, state: str, old: dict) -> None:
    started = ("lifecycle-start:0", _request("create"), "completed")
    assert _left(_saved(tmp_path, ONE, started, (STOP, _request(old=old), state))) == set()


@pytest.mark.parametrize(("operation_id", "request_json"), [
    pytest.param(STOP, _request(keepIntent=True), id="daemon"),
    pytest.param("member-handover:1", _request(), id="handover"),
    pytest.param("agent-stop-runtime:1", _request(), id="other-program-takes-over"),
    pytest.param("lifecycle-start-resume-undo:1", _request(), id="undone-start"),
    pytest.param("workflow-1", _request(interruptionReason="done"), id="workflow"),
])
def test_a_stop_that_was_not_meant_to_last_keeps_the_row(tmp_path: Path, operation_id: str, request_json: bytes) -> None:
    assert _left(_saved(tmp_path, ONE, (operation_id, request_json, "running"))) == {("claude", "a")}


@pytest.mark.parametrize("state", ["running", "compensating", "completed", "compensated"])
@pytest.mark.parametrize(("kind", "harness"), [("create", "claude"), ("resume", "claude"), ("create", "codex")])
def test_a_newer_start_keeps_the_row(tmp_path: Path, kind: str, harness: str, state: str) -> None:
    newer = ("lifecycle-start:2", _request(kind, harness), state)
    assert _left(_saved(tmp_path, ONE, (STOP, _request(), "running"), newer)) == {("claude", "a")}


@pytest.mark.parametrize("state", ["compensated", "failed"])
def test_a_stop_that_settled_without_stopping_keeps_the_row(tmp_path: Path, state: str) -> None:
    assert _left(_saved(tmp_path, ONE, (STOP, _request(), state))) == {("claude", "a")}


@pytest.mark.parametrize("damage", DAMAGED)
def test_a_damaged_stop_is_not_guessed(tmp_path: Path, damage: str) -> None:
    assert _left(_saved(tmp_path, ONE, (STOP, DAMAGED[damage], "running"))) == {("claude", "a")}


@pytest.mark.parametrize("damage", DAMAGED)
def test_a_damaged_newer_operation_may_be_a_start(tmp_path: Path, damage: str) -> None:
    newer = ("lifecycle-start:2", DAMAGED[damage], "running")
    assert _left(_saved(tmp_path, ONE, (STOP, _request(), "running"), newer)) == {("claude", "a")}


def test_a_journal_row_with_a_damaged_id_does_not_stop_the_store_from_opening(tmp_path: Path) -> None:
    path = _saved(tmp_path, ONE, (STOP, _request(), "running"), ("other", _request("create", name="b"), "running"))
    with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db, db:
        db.execute("UPDATE lifecycle_operations SET operation_id = CAST(? AS TEXT) WHERE operation_id = 'other'", (b"\xff",))
    assert _left(path) == set()


def test_only_the_stopped_member_of_an_agent_is_removed(tmp_path: Path) -> None:
    rows = (("claude", "a", "a"), ("codex", "a", "helper"), ("pi", "b", "b"))
    stop = (STOP, _request(harness="codex", member="helper"), "running")
    assert _left(_saved(tmp_path, rows, stop)) == {("claude", "a"), ("pi", "b")}


def test_several_unfinished_stops_each_count(tmp_path: Path) -> None:
    rows = (("claude", "a", "a"), ("codex", "a", "helper"), ("pi", "b", "b"))
    stops = (STOP, _request(), "running"), ("lifecycle-down:2", _request(harness="pi", name="b"), "compensating")
    assert _left(_saved(tmp_path, rows, *stops)) == {("codex", "helper")}


def test_an_operation_of_the_cell_reconciler_does_not_hide_the_stop(tmp_path: Path) -> None:
    effect = ("cell-reconcile:c:e:1:a:cell.member.ensure", b'{"cellId":"c","member":"a"}', "running")
    assert _left(_saved(tmp_path, ONE, (STOP, _request(), "running"), effect)) == set()
