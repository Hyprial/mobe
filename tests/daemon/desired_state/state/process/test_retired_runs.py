"""What an older version stored for Agents without a terminal starts nothing and stops nothing.

The old rows are written with SQL, because no code writes them any more.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore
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
    with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db, db:
        db.executemany(
            "INSERT INTO harnesses(harness, name, member, headless, args_json, ownership, command_json, "
            "session_ref, status) VALUES(?, 'old', 'old', 1, '[]', 'managed', '[]', 'old-session', 'running')",
            [(harness,) for harness in OLD],
        )
    return path


def _names(state: DesiredState) -> set[tuple[str, str]]:
    return {(row.harness, row.name) for row in state.harnesses}


def _assert_nothing_old(state: DesiredState) -> None:
    assert _names(state) == {("claude", "terminal"), ("jev", "worker")}
    assert {row.resource_key for row in state.lifecycle_resources} == {"harness:claude:terminal"}
    assert {row.resource_key for row in state.lifecycle_receipts} == {"harness:claude:terminal"}


def test_old_rows_are_left_out_and_the_agent_can_be_started_again(tmp_path: Path) -> None:
    store = DesiredStateStore(_saved(tmp_path))
    _assert_nothing_old(store.load())
    with closing(sqlite3.connect(tmp_path / "lifecycle-operations.sqlite3")) as db:
        assert {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in (
            "harnesses", "lifecycle_resources", "lifecycle_receipts",
        )} == {"harnesses": 2, "lifecycle_resources": 1, "lifecycle_receipts": 1}
    assert store.incomplete_harness_lifecycle_resources() == ("claude:terminal",)

    store.upsert_harness(HarnessLaunchSpec("claude", "old"), require_absent=True)

    row = DesiredStateStore(store.legacy_path).harness_spec("old")
    assert row is not None and row.headless is False and row.session_ref is None


def test_old_rows_of_a_json_document_are_left_out(tmp_path: Path) -> None:
    document = json.loads(_saved(tmp_path).read_text(encoding="utf-8"))
    document["providers"] += [
        {"provider": harness, "name": "old", "headless": True, "args": [], "ownership": "managed"}
        for harness in OLD
    ]
    _assert_nothing_old(DesiredState.from_json(document))


@pytest.mark.parametrize("row", [None, "text", {"headless": True}, {"provider": "other", "headless": True}])
def test_a_damaged_row_is_still_an_error(row: object) -> None:
    with pytest.raises(ValueError):
        DesiredState.from_json({"schemaVersion": 3, "providers": [row], "interactiveSessions": []})
