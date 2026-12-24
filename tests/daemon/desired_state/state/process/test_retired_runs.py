"""An Agent that ran without a terminal becomes one that is not running.

The old rows are written with SQL, because no code writes them any more.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore
from mobe.core.runtime.agent.interface import take_replaced_session
from mobe.core.runtime.ports import StoredLifecycleReceipt, StoredLifecycleResource
from mobe.kernel import HarnessLaunchSpec

OLD = ("claude", "codex", "pi", "agy")


def _saved(tmp_path: Path) -> Path:
    path = tmp_path / "desired-state.json"
    kept = HarnessLaunchSpec("claude", "terminal"), HarnessLaunchSpec("jev", "worker")
    resources, receipts = [], []
    for harness, name in (*((harness, "old") for harness in OLD), ("claude", "terminal")):
        key = f"harness:{harness}:{name}"
        resources.append(StoredLifecycleResource(
            "harness", key, f"token-{harness}-{name}", True,
            {"provider": harness, "name": name, "headless": name == "old", "args": [], "ownership": "managed"},
        ))
        receipts.append(StoredLifecycleReceipt.from_json({
            "domain": "harness", "attemptToken": f"{key}:forward:0", "operationId": key,
            "resourceKey": key, "resourceToken": f"token-{harness}-{name}", "completed": False,
        }))
    DesiredStateStore(path).save(DesiredState(
        harnesses=kept, lifecycle_resources=tuple(resources), lifecycle_receipts=tuple(receipts),
    ))
    for harness in OLD:
        _old_row(tmp_path, harness)
    return path


def _old_row(tmp_path: Path, harness: str, *, name: str = "old", args: tuple[str, ...] = (),
             status: str = "running") -> None:
    with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db, db:
        db.execute(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, cwd, command_json, "
            "model, session_ref, status) VALUES(?, ?, ?, 1, ?, 'managed', '/work', ?, 'model-1', ?, ?)",
            (harness, name, f"{harness}-{name}", json.dumps(args), json.dumps([f"/bin/{harness}"]),
             f"session-{harness}", status),
        )


def _assert_ended(state: DesiredState) -> None:
    old = {row.harness: row for row in state.harnesses if row.name == "old"}
    assert set(old) == set(OLD)
    for harness, row in old.items():
        assert (row.status, row.headless, row.session_ref) == ("stopped", False, None)
        assert (row.cwd, row.command, row.model) == ("/work", (f"/bin/{harness}",), "model-1")
    assert {(row.harness, row.name, row.status) for row in state.harnesses if row.name != "old"} == {
        ("claude", "terminal", "running"), ("jev", "worker", "running"),
    }
    assert {row.resource_key for row in state.lifecycle_resources} == {"harness:claude:terminal"}
    assert {row.resource_key for row in state.lifecycle_receipts} == {"harness:claude:terminal"}


def test_old_rows_become_ended_terminals_and_are_written_once(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    store = DesiredStateStore(path)
    _assert_ended(store.load())
    with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM harnesses WHERE headless=1 AND harness!='jev'").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM lifecycle_receipts").fetchone() == (1,)
    assert store.incomplete_harness_lifecycle_resources() == ("claude:terminal",)
    _assert_ended(DesiredStateStore(path).load())


@pytest.mark.parametrize("harness", OLD)
def test_the_old_conversation_id_is_given_out_once(tmp_path: Path, harness: str) -> None:
    store = DesiredStateStore(_saved(tmp_path))
    member = f"{harness}-old"
    assert take_replaced_session(store.state_db, harness, member) == f"session-{harness}"
    assert take_replaced_session(store.state_db, harness, member) is None
    assert take_replaced_session(store.state_db, "claude", "terminal") is None


def test_the_old_rows_of_a_json_document_become_ended_terminals(tmp_path: Path) -> None:
    store = DesiredStateStore(_saved(tmp_path))
    document = store.load().to_json()
    for row in document["providers"]:
        if row["name"] == "old":
            row.update(headless=True, sessionRef="old-session")
            row.pop("status")
    _assert_ended(DesiredState.from_json(document))


@pytest.mark.parametrize(("harness", "args", "kept"), [
    ("codex", ("--ask-for-approval", "never", "--model", "m"), ("--model", "m")),
    ("codex", ("-a=never", "--sandbox", "read-only"), ("--sandbox", "read-only")),
    ("codex", ("-a", "on-request"), ("-a", "on-request")),
    ("codex", ("--dangerously-bypass-approvals-and-sandbox",), ()),
    ("claude", ("--max-turns", "3", "--output-format=json", "--verbose"), ("--verbose",)),
    ("claude", ("--include-partial-messages", "--permission-mode", "plan"), ("--permission-mode", "plan")),
    ("pi", ("--approve", "--offline"), ("--approve", "--offline")),
])
def test_arguments_that_need_a_run_without_a_terminal_are_dropped(
    tmp_path: Path, harness: str, args: tuple[str, ...], kept: tuple[str, ...]
) -> None:
    path = tmp_path / "desired-state.json"
    DesiredStateStore(path).save(DesiredState())
    _old_row(tmp_path, harness, args=args)
    row, = DesiredStateStore(path).load().harnesses
    assert row.args == kept


def test_a_row_that_another_program_took_over_is_dropped() -> None:
    old = {"name": "a", "member": "a", "headless": True, "args": [], "ownership": "managed"}
    state = DesiredState.from_json({
        "schemaVersion": 3, "interactiveSessions": [],
        "providers": [{**old, "provider": "codex", "status": "stopped"}, {**old, "provider": "claude"}],
    })
    assert [(row.harness, row.status) for row in state.harnesses] == [("claude", "stopped")]


@pytest.mark.parametrize("row", [None, "text", {"headless": True}, {"provider": "other", "headless": True}])
def test_a_damaged_row_is_still_an_error(row: object) -> None:
    with pytest.raises(ValueError):
        DesiredState.from_json({"schemaVersion": 3, "providers": [row], "interactiveSessions": []})
