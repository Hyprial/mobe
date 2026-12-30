"""Closed Agent schemas track producer keys, including conditional status overlays.

S9 layer F, 2026-12-09: the interactive session recovery cleanup that set
``recoveryStatus``, ``recoveryError`` and ``recoveryCleanup`` is deleted.  Field
deletion is deferred (owner, 2026-12-09), so the closed row keeps the three
optional keys while no producer emits them; the test names them as retired and
pins that no producer brings them back.
"""
import ast
from dataclasses import replace
import inspect
import textwrap
from typing import get_args

from jsonschema import Draft202012Validator

from mobe.core.domain.cells.observability.model import (
    BaseRunState, ObservationHealth, RunCertainty, RunFacts, RunScope, RunState,
)
from mobe.core.domain.cells.observability.policy import RunPolicy
from mobe.core.domain.cells.observability.reducer import derive_run_state
from mobe.core.edge.api.request_catalog.agent import AGENT_LIST_SPEC
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from tests.support.user_cell.retained import install_retained_user_agent
from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleState, _LifecycleStore
from mobe.kernel import HarnessLaunchSpec, ipc_errors
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.ipc.contracts.agent.test_read_specs import app as app
from tests.daemon.lifecycle.process.manager.support import _spec
from tests.support.members.model_binding import MODEL, configure_cells, save_agent_model

_RETIRED_UNPRODUCED_KEYS = frozenset({"recoveryStatus", "recoveryError", "recoveryCleanup"})
_REMOVED_HOSTING_KEYS = frozenset({"hosted", "hostedBy"})


def _literal_dict_keys(function):
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    return {
        key.value for node in ast.walk(tree) if isinstance(node, ast.Dict)
        for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }


def test_closed_agent_results_omit_hosting_fields():
    from mobe.core.edge.api.request_catalog.agent.admin.specs import GET_SPEC
    from mobe.core.edge.api.request_catalog.agent.lifecycle import AGENT_CREATE_SPEC
    from mobe.core.edge.api.request_catalog.message.directory import TARGETS_SPEC

    create = AGENT_CREATE_SPEC.result_schema["properties"]
    for row in (
        create["agent"],
        create["resumeSnapshot"],
        GET_SPEC.result_schema["properties"]["agent"],
        AGENT_LIST_SPEC.result_schema["properties"]["agents"]["items"],
        TARGETS_SPEC.result_schema["properties"]["targets"]["items"],
    ):
        assert row["additionalProperties"] is False
        assert _REMOVED_HOSTING_KEYS.isdisjoint(row["properties"])
        assert _REMOVED_HOSTING_KEYS.isdisjoint(row["required"])


def test_closed_agent_row_equals_producer_keys(app, monkeypatch):
    agent = app.agents.create("shape-worker", preferred_harness="codex")
    row = AGENT_LIST_SPEC.result_schema["properties"]["agents"]["items"]
    waiting_row = app.agent_request("agent.list", {})["agents"][0]
    assert "startupFailure" not in waiting_row
    assert waiting_row["restoreStatus"] == "waiting-for-model"
    assert waiting_row["waitingForModel"] == [{"member": agent.uri}]
    Draft202012Validator(row).validate(waiting_row)
    app.user_id = uid_for(f"user:{app.owner}")
    assert configure_cells(app, monkeypatch) is not None
    app._agent_cell_registrar.settle("shape-worker")
    saved = save_agent_model(app, "shape-worker", "codex")
    binding = {key: saved[key] for key in ("bindingRef", "bindingRevision")}
    assert "startupFailure" not in app.agent_request("agent.list", {})["agents"][0]
    store = _LifecycleStore(app.state_db)
    target = replace(_spec(agent.actor), actor=agent.uri)
    target = replace(
        target,
        harness=replace(target.harness, cwd=agent.cwd, model=MODEL, model_binding=binding),
    )
    failed = replace(LifecycleOperation.create("shape-start-failed", target),
                     observed_entity_token=agent.entity_token)
    store.reserve(failed)
    store.set_state(failed.operation_id, LifecycleState.COMPENSATED,
                    "Harness did not become ready", ipc_errors.HARNESS_START_FAILED)
    with monkeypatch.context() as patch:
        patch.setattr(app, "_lifecycle_manager", store)
        patch.setattr(app, "_old_codex", {(agent.agent_id, agent.uri): "ended"}, raising=False)
        observed = app.agent_request("agent.list", {})["agents"][0]
        assert observed["startupFailure"]["operationId"] == failed.operation_id
        assert set(observed["startupFailure"]) == set(row["properties"]["startupFailure"]["properties"])
        assert observed["oldPrograms"] == [{"member": agent.uri, "result": "ended"}]
        Draft202012Validator(row).validate(observed)
        store.reserve(LifecycleOperation.create("shape-start-retry", target))
        assert "startupFailure" not in app.agent_request("agent.list", {})["agents"][0]
    with monkeypatch.context() as patch:
        from mobe.core.app.terminals import members as terminal_members

        app.desired_state.upsert_harness(
            HarnessLaunchSpec("pi", agent.actor, False, session_ref="held-session", status="stopped")
        )
        patch.setattr(app, "_refused_for_session", {(agent.agent_id, agent.actor)}, raising=False)
        patch.setattr(terminal_members, "pi_session_holder", lambda *_args: "holder-member")
        session_row = app.agent_request("agent.list", {})["agents"][0]
        assert session_row["sessionInUse"] == [{"member": agent.actor, "usedBy": "holder-member"}]
        Draft202012Validator(row).validate(session_row)
        app.desired_state.remove_harness("pi", agent.actor)
    produced = set(agent.to_json()) - {"entityToken"}
    produced |= set(app._agent_liveness.snapshot(agent.actor))
    produced |= _literal_dict_keys(app.agent_status_json)
    produced |= _literal_dict_keys(app._restore_agent_projection)
    produced |= set(app._cell_run_state_field(agent.uri))
    produced |= set(waiting_row) | set(observed) | set(session_row)
    install_retained_user_agent(app)
    retained = app.agent_request("agent.get", {"name": USER_AGENT_NAME})["agent"]
    assert retained["userAgent"] is True and retained["userActor"]
    assert _REMOVED_HOSTING_KEYS.isdisjoint(retained)
    listed = app.agent_request("agent.list", {"includeUserAgent": True})["agents"]
    assert [item["uri"] for item in listed] == [agent.uri]
    assert {"userAgent", "userActor"}.isdisjoint(listed[0])
    assert not produced & _RETIRED_UNPRODUCED_KEYS
    assert _REMOVED_HOSTING_KEYS.isdisjoint(produced)
    assert produced | _RETIRED_UNPRODUCED_KEYS == set(row["properties"])


def test_hidden_agent_status_fields_only_belong_to_reads_that_can_return_them(app):
    from mobe.core.edge.api.request_catalog.agent import harness_args, lifecycle

    install_retained_user_agent(app)
    read = app.handle("agent.harness-args.get", {"name": USER_AGENT_NAME})
    Draft202012Validator(harness_args.GET_SPEC.result_schema).validate(read)
    assert read["agent"]["userActor"] == f"user:{app.owner}"
    assert read["agent"]["userAgent"] is True
    for spec in (lifecycle.AGENT_CREATE_SPEC, harness_args.SET_SPEC, harness_args.CLEAR_SPEC):
        row = spec.result_schema["properties"]["agent"]
        assert {"userActor", "userAgent"}.isdisjoint(row["properties"])


def test_run_state_shape_and_enum_sources(app):
    app.agents.create("shape-run")
    result = app.agent_request("agent.list", {})["agents"][0]["runState"]
    schema = AGENT_LIST_SPEC.result_schema["properties"]["agents"]["items"]["properties"]["runState"]
    assert set(result) == set(schema["properties"])
    for key, source in (("state", RunState), ("baseState", BaseRunState),
                        ("certainty", RunCertainty), ("scope", RunScope),
                        ("observationHealth", ObservationHealth)):
        assert set(schema["properties"][key]["enum"]) == set(get_args(source))
    projected = derive_run_state(RunFacts(), RunPolicy(), now_ms=100, monotonic_ms=100)
    assert set(projected) == set(schema["properties"]) - {"lastKnown", "epoch", "revision", "runtimeIncarnation"}
    for key in ("coverage", "thresholds"):
        assert set(projected[key]) == set(schema["properties"][key]["properties"])
