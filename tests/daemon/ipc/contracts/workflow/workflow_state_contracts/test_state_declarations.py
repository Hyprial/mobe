"""B5b workflow state declaration, result-schema, and router-retirement pins."""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
import textwrap
from typing import Any

from jsonschema import Draft202012Validator
import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import (
    METHOD_REGISTRY,
    MIGRATED_METHODS,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.kernel import (
    DaemonRequestError,
    WorkerBinding,
    WorkerChannelError,
    bound_request,
    ipc_errors,
)
from tests.daemon.ipc.contracts.fallback_guard.test_migrated_fallbacks import (
    _Host,
    _WithoutOne,
)

from .support import (
    MUTATING_METHODS,
    REQUIRED_PARAM_FIELDS,
    STATE_METHODS,
    ProxyApp,
    params_for,
    result_for,
    sample_history_status_result,
    sample_local_inspect_result,
    sample_node,
    sample_remote_inspect_reachable,
    sample_remote_inspect_unavailable,
    sample_status_result,
)

ROOT = Path(__file__).resolve().parents[6]


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    return binding


def _string_constants(source: str) -> set[str]:
    tree = ast.parse(textwrap.dedent(source))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_b5b_registry_migration_router_only_and_baseline_accounting() -> None:
    expected = set(STATE_METHODS)
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert "workflow.history.list" in METHOD_REGISTRY
    assert "workflow.history.list" in MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(
            encoding="utf-8"
        )
    )
    assert expected.isdisjoint(baseline["methods"])
    assert "workflow.history." not in baseline["prefixes"]


def test_cli_architecture_baseline_drops_the_four_workflow_state_rows() -> None:
    findings = json.loads(
        (
            ROOT / "scripts/ci/daemon-request-architecture-baseline.json"
        ).read_text(encoding="utf-8")
    )["findings"]
    undeclared = [
        row for row in findings if row["kind"] == "undeclared-method"
    ]
    assert not any(
        any(method in row["subject"] for method in STATE_METHODS)
        for row in undeclared
    )


@pytest.mark.parametrize("method", STATE_METHODS)
def test_declarations_pin_ipc_only_handler_validation_mutation_and_audience(
    method: str,
) -> None:
    spec = _binding(method).spec
    mutates = method in MUTATING_METHODS
    assert spec.owner == "daemon.workflow"
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is mutates
    assert spec.retry == ("never" if mutates else "safe")
    assert spec.idempotency is not None
    assert spec.idempotency.mode == ("never" if mutates else "safe")
    assert set(spec.audience) == {"local-operator", "bound-agent"}
    assert spec.result_schema


@pytest.mark.parametrize("method", STATE_METHODS)
def test_open_legacy_params_are_copied_and_delegated_to_status_group(
    method: str,
) -> None:
    spec = _binding(method).spec
    assert spec.params_schema["type"] == "object"
    assert REQUIRED_PARAM_FIELDS[method] <= set(
        spec.params_schema["properties"]
    )
    assert spec.params_schema.get("additionalProperties") is not False
    params = params_for(method)
    params["legacyExtension"] = {"any": [None, True, 3, "value"]}
    assert Draft202012Validator(spec.params_schema).is_valid(params)
    app = ProxyApp()

    assert (
        METHOD_REGISTRY.invoke(
            app, method, params, trusted_message_origin="ipc"
        )
        == result_for(method)
    )
    assert app.calls == [(method, params)]
    assert app.calls[0][1] is not params


@pytest.mark.parametrize("method", ("workflow.status", "workflow.cancel"))
@pytest.mark.parametrize(
    "result",
    [
        sample_status_result(),
        sample_status_result(include_roster=False),
        sample_status_result(
            state="completed",
            closed_at=1_800_000_001_000,
            reason_ref="result:done",
            worker_cleanup="complete",
            nodes=[sample_node(state="done", flag=True, output_text="done")],
        ),
        sample_status_result(
            state="cancelled",
            closed_at=1_800_000_002_000,
            reason_ref="workflow:cancelled",
            worker_cleanup="pending",
            nodes=[
                sample_node(
                    state="cancelled",
                    delivery_failure_code="TARGET_UNRESOLVED",
                )
            ],
        ),
        sample_status_result(
            parent_graph_id="wf-parent",
            parent_node_id="expand-1",
            edges=[{"from": "step-a", "to": "step-b", "kind": "forward"}],
            nodes=[
                {
                    **sample_node(node_id="expand-1", state="requested"),
                    "kind": "expansion",
                    "systemOwned": True,
                    "childGraphId": "wf-child",
                    "childState": "running",
                    "expansionDigest": "b" * 64,
                    "childNodes": [
                        {
                            "nodeId": "sub-1",
                            "state": "requested",
                            "reasonRef": None,
                        }
                    ],
                    "worktreeCleanup": [
                        {
                            "nodeId": "sub-1",
                            "state": "planned",
                            "reason": None,
                        }
                    ],
                }
            ],
        ),
    ],
    ids=[
        "active-with-roster",
        "pre-v15-without-roster",
        "completed-with-output-and-cleanup",
        "cancelled-with-delivery-failure",
        "parent-and-expansion-placeholder",
    ],
)
def test_status_and_cancel_result_variants_survive_validation(
    method: str, result: dict[str, Any]
) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, method, params_for(method)) == result


@pytest.mark.parametrize(
    "result",
    [
        sample_local_inspect_result(),
        sample_local_inspect_result(include_roster=False),
        sample_local_inspect_result(
            output_text="final output",
            worker_cleanup="complete",
            events=[
                {
                    "schema": "mobe-progress-event/v1",
                    "progressEvent": True,
                    "message": "running check",
                    "summary": "running check",
                    "deliveryId": "workflow-msg-1",
                    "conversationId": "pac-wf-1",
                    "actor": "agent:op:node-1:beta",
                    "harness": "pi",
                    "phase": "tool-call",
                    "seq": 0,
                    "emittedAtMs": 1_800_000_000_100,
                    "toolCallId": "call-0",
                    "toolName": "read_file",
                }
            ],
        ),
        sample_remote_inspect_reachable(),
        sample_remote_inspect_unavailable(),
    ],
    ids=[
        "local-active",
        "local-without-roster",
        "local-completed-with-progress",
        "remote-reachable",
        "remote-unavailable",
    ],
)
def test_node_inspect_local_and_remote_variants_survive_validation(
    result: dict[str, Any],
) -> None:
    app = ProxyApp(result=result)
    assert (
        METHOD_REGISTRY.invoke(
            app, "workflow.node.inspect", params_for("workflow.node.inspect")
        )
        == result
    )


@pytest.mark.parametrize(
    "result",
    [
        sample_history_status_result(
            cutover_cancelled=True, with_extra_columns=True
        ),
        sample_history_status_result(
            cutover_cancelled=False, with_extra_columns=True
        ),
        {
            "run_id": "minimal",
            "name": None,
            "state": None,
            "sender": "user:op",
            "created_at_ms": "legacy-time",
            "finished_at_ms": 1.5,
            "legacy_extra": 42,
            "createdAtMs": "legacy-time",
            "deliveries": [],
            "runId": "minimal",
            "backend": "legacy-archive",
            "readOnly": True,
            "targets": [],
            "priorState": None,
            "cutoverReason": None,
        },
    ],
    ids=["cutover-cancelled", "already-terminal", "minimal-dynamic-scalars"],
)
def test_history_status_archive_variants_survive_validation(
    result: dict[str, Any],
) -> None:
    app = ProxyApp(result=result)
    assert (
        METHOD_REGISTRY.invoke(
            app,
            "workflow.history.status",
            params_for("workflow.history.status"),
        )
        == result
    )


@pytest.mark.parametrize("method", STATE_METHODS)
def test_invalid_results_are_refused_without_marker_leak(method: str) -> None:
    marker = "injected-workflow-state-marker"
    if method == "workflow.history.status":
        bad_result: dict[str, Any] = {
            "runId": "legacy-1",
            "backend": f"forged-{marker}",
            "readOnly": False,
        }
    else:
        bad_result = {**result_for(method), "unexpected": marker}
    app = ProxyApp(result=bad_result)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)


def test_legacy_router_branches_and_history_prefix_retire() -> None:
    handle_source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    handle_strings = _string_constants(handle_source)
    for method in STATE_METHODS:
        assert method not in handle_strings
        assert method in ipc_router._IPC_STATS_METHODS
    assert 'if method == "down":' in handle_source
    assert 'if method == "worker.channel.request":' in handle_source
    assert 'if method == "autoupdate.trigger":' in handle_source

    helper_source = inspect.getsource(
        DaemonApplication._ipc_workflow_status_group
    )
    assert 'startswith("workflow.history.")' not in helper_source
    assert 'endswith("list")' not in helper_source


@pytest.mark.parametrize("method", STATE_METHODS)
def test_missing_binding_cannot_fall_back_to_legacy_router(
    method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert method in ipc_router.METHOD_REGISTRY
    assert method in ipc_router.MIGRATED_METHODS
    monkeypatch.setattr(
        ipc_router,
        "METHOD_REGISTRY",
        _WithoutOne(ipc_router.METHOD_REGISTRY, method),
    )
    with pytest.raises(DaemonRequestError) as caught:
        _Host().handle(method, {}, _trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND


@pytest.mark.parametrize("method", STATE_METHODS)
def test_worker_relay_continues_to_refuse_workflow_state_methods(
    method: str,
) -> None:
    binding = WorkerBinding("agent:op:node-1:beta", "session-beta", "epoch-1")
    with pytest.raises(WorkerChannelError) as caught:
        bound_request(
            {"version": 1, "id": "1", "method": method, "params": {}},
            binding,
        )
    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
