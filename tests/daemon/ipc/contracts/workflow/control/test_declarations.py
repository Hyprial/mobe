"""B5a declarations retain independent IPC request contracts."""

import pytest
from jsonschema import Draft202012Validator

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS

METHODS = (
    "dispatch.matrix.resolve",
    "workflow.remote.current",
    "workflow.worker.stop",
    "workflow.worker.restart",
    "workflow.start",
    "workflow.plan",
    "workflow.expansion.plan",
    "workflow.complete",
    "workflow.fail",
)

PARAMS = {
    "dispatch.matrix.resolve": {"tier": "fast", "name": "worker"},
    "workflow.remote.current": {"messageId": "message-1"},
    "workflow.worker.stop": {"graphId": "graph-1", "actorName": "worker"},
    "workflow.worker.restart": {"graphId": "graph-1", "actorName": "worker"},
    "workflow.start": {"yaml": "version: 2", "operationKey": "op-1"},
    "workflow.plan": {"yaml": "version: 2"},
    "workflow.expansion.plan": {"graphId": "graph-1", "nodeId": "slot", "yaml": "version: 2"},
    "workflow.complete": {"graphId": "graph-1", "nodeId": "node-1", "requestId": "request-1", "reasonRef": "evidence:one"},
    "workflow.fail": {"graphId": "graph-1", "nodeId": "node-1", "requestId": "request-1", "reasonRef": "evidence:one"},
}


@pytest.mark.parametrize("method", METHODS)
def test_each_method_has_its_own_ipc_only_handler_validated_spec(method):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    spec = binding.spec
    assert spec.name == method
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.params_schema["type"] == "object"
    assert set(PARAMS[method]) <= set(spec.params_schema["properties"])
    assert Draft202012Validator(spec.params_schema).is_valid(PARAMS[method])
    assert spec.result_schema
    assert method in MIGRATED_METHODS
    assert method not in ROUTER_ONLY_METHODS


def test_only_worker_restart_declares_the_recovery_errors():
    restart = METHOD_REGISTRY.get("workflow.worker.restart").spec
    stop = METHOD_REGISTRY.get("workflow.worker.stop").spec
    assert {error.code for error in restart.errors} == {
        *(error.code for error in stop.errors),
        "WORKFLOW_DEADLINE_EXPIRED", "PAC_GRAPH_CLOSED",
        "WORKFLOW_ARTIFACT_CHANGED", "WORKFLOW_ARTIFACT_UNAVAILABLE",
    }
