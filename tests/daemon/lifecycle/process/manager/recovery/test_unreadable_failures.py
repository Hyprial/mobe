"""A saved start failure that cannot be read is left out of the Agent list, and the log does not quote it.

Two Agents failed to start. The saved operation of one of them is damaged with SQL afterwards, in a field whose value
the decoder's error repeats. The daemon application and the journal are real.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleState, _LifecycleStore
from mobe.kernel import ipc_errors
from tests.daemon.ipc.contracts.agent.test_read_specs import app as app
from tests.daemon.lifecycle.process.manager.support import _spec

SECRET = "text-of-the-row"


@pytest.mark.parametrize("value", [SECRET, 10 ** 400], ids=["word", "huge"])
def test_a_damaged_start_failure_hides_only_itself(app, monkeypatch, caplog, value) -> None:  # type: ignore[no-untyped-def]
    store = _LifecycleStore(app.state_db)
    for name in ("healthy", "damaged"):
        agent = app.agents.create(name, preferred_harness="codex")
        target = replace(_spec(agent.actor), actor=agent.uri)
        target = replace(target, harness=replace(target.harness, cwd=agent.cwd))
        store.reserve(replace(LifecycleOperation.create(name, target), observed_entity_token=agent.entity_token))
        store.set_state(name, LifecycleState.COMPENSATED, "Harness did not become ready", ipc_errors.HARNESS_START_FAILED)
    with closing(sqlite3.connect(app.state_dir / "lifecycle-operations.sqlite3")) as db, db:
        saved, = db.execute("SELECT request_json FROM lifecycle_operations WHERE operation_id = 'damaged'").fetchone()
        request = json.loads(saved)
        request["target"]["harness"]["turnTimeoutSeconds"] = value
        db.execute("UPDATE lifecycle_operations SET request_json = ? WHERE operation_id = 'damaged'", (json.dumps(request),))
    monkeypatch.setattr(app, "_lifecycle_manager", store)
    caplog.clear()
    rows = {row["actor"]: row for row in app.agent_request("agent.list", {})["agents"]}
    assert rows["healthy"]["startupFailure"]["operationId"] == "healthy"
    assert "startupFailure" not in rows["damaged"]
    assert "LegacyLifecycleOperationError" in caplog.text
    assert SECRET not in caplog.text and str(value) not in caplog.text
