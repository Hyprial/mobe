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
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.ipc.contracts.agent.test_read_specs import app as app
from tests.daemon.lifecycle.process.manager.support import _spec
from tests.support.members.model_binding import MODEL, configure_cells, save_agent_model

SECRET = "text-of-the-row"


@pytest.mark.parametrize("value", [SECRET, 10 ** 400], ids=["word", "huge"])
def test_a_damaged_start_failure_hides_only_itself(app, monkeypatch, caplog, value) -> None:  # type: ignore[no-untyped-def]
    app.user_id = uid_for(f"user:{app.owner}")
    assert configure_cells(app, monkeypatch) is not None
    store = _LifecycleStore(app.state_db)
    for name in ("healthy", "damaged"):
        agent = app.agents.create(name, preferred_harness="codex")
        app._agent_cell_registrar.settle(agent.actor)
        saved = save_agent_model(app, name, "codex")
        binding = {key: saved[key] for key in ("bindingRef", "bindingRevision")}
        target = replace(_spec(agent.actor), actor=agent.uri)
        target = replace(
            target,
            harness=replace(target.harness, cwd=agent.cwd, model=MODEL, model_binding=binding),
        )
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


def test_startup_models_falls_back_to_entity_token_and_stays_fail_closed(app) -> None:
    from types import SimpleNamespace

    from mobe.core.app.application.model_binding.facts import StartupModels
    from mobe.identity import AgentError
    from mobe.kernel import HarnessLaunchSpec

    agent = app.agents.create("no-agent-id-worker", preferred_harness="codex")
    legacy_agent = replace(agent, entity_token="legacy-non-uuid-token")
    with pytest.raises(AgentError):
        _ = legacy_agent.agent_id
    spec = HarnessLaunchSpec(harness="codex", name=legacy_agent.actor, headless=False, cwd=legacy_agent.cwd)
    empty = SimpleNamespace(
        model_bindings=(),
        model_binding_operations=(),
        model_agent_lifecycle=(),
    )
    assert StartupModels(empty).matches(app, legacy_agent, spec) is True

    pinned_spec = replace(spec, model_binding={"bindingRef": "mb.test", "bindingRevision": 1})
    assert StartupModels(empty).matches(app, legacy_agent, pinned_spec) is False

    pending_op = SimpleNamespace(
        agent_id=legacy_agent.entity_token,
        member_id=legacy_agent.uri,
        phase="prepared",
    )
    with_pending = SimpleNamespace(
        model_bindings=(),
        model_binding_operations=(pending_op,),
        model_agent_lifecycle=(),
    )
    assert StartupModels(with_pending).matches(app, legacy_agent, spec) is False

    with_cleaning = SimpleNamespace(
        model_bindings=(),
        model_binding_operations=(),
        model_agent_lifecycle=(SimpleNamespace(agent_id=legacy_agent.entity_token),),
    )
    assert StartupModels(with_cleaning).matches(app, legacy_agent, spec) is False
