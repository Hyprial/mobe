"""Worker control and remote outcomes against real PAC services."""

import pytest

from mobe.core.app.application.workflows import _WorkflowSurfaceMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.daemon.pac.workflows.delivery.test_pac_remote_workflow import (
    dispatch,
    pair as pair,
    params as outcome_params,
)
from tests.daemon.pac.workflows.runtime.test_pac_workflow_worker_cli import (
    OWNER,
    _start,
    service as service,
)


class WorkflowApplication(_WorkflowSurfaceMixin):
    def __init__(self, service, source, remote=None):
        self._workflow_service = service
        self._remote_workflow = remote
        self.source = source

    def _workflow_caller(self, params):
        return self.source

    def _workflow_creator(self, source, graph_id=None):
        return source


def call(app, method, params, registered):
    if registered:
        return METHOD_REGISTRY.invoke(app, method, params)
    if method.startswith("workflow.worker."):
        return app._ipc_workflow_worker_control(method, params)
    return app._ipc_workflow_complete_or_fail(method, params)


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
@pytest.mark.parametrize("method", ["workflow.worker.stop", "workflow.worker.restart"])
def test_worker_owner_fence_and_success(service, method, registered):
    svc, _sender = service
    graph = _start(svc)
    actor = next(node["actorNode"] for node in svc.status(run_id=graph)["nodes"] if node["nodeId"] == "first")
    params = {"graphId": graph, "actorName": actor}
    app = WorkflowApplication(svc, "user:intruder")
    before = svc.status(run_id=graph)
    with pytest.raises(DaemonRequestError) as denied:
        call(app, method, params, registered)
    assert denied.value.code == "WORKFLOW_NOT_OWNER"
    assert svc.status(run_id=graph) == before


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
@pytest.mark.parametrize("method", ["workflow.worker.stop", "workflow.worker.restart"])
def test_worker_owner_success(service, method, registered):
    svc, _sender = service
    graph = _start(svc)
    actor = next(node["actorNode"] for node in svc.status(run_id=graph)["nodes"] if node["nodeId"] == "first")
    result = call(WorkflowApplication(svc, OWNER), method, {"graphId": graph, "actorName": actor}, registered)
    assert result["graphId"] == graph


@pytest.mark.parametrize("registered", [False, True], ids=["producer", "registry"])
@pytest.mark.parametrize("method", ["workflow.complete", "workflow.fail"])
def test_remote_outcome_injects_principal_and_replays_once(pair, method, registered):
    origin, executor, _mesh = pair
    graph, grant = dispatch(pair)
    app = WorkflowApplication(executor._workflow_service, grant["owner"], executor.remote)
    params = outcome_params(grant)
    first = call(app, method, params, registered)
    second = call(app, method, params, registered)
    assert first == second
    assert first["actingPrincipal"] == grant["owner"]
    assert first["returnState"] == "accepted"
    origin._workflow_service._tick()
    assert origin._workflow_service.status(run_id=graph)["state"] == (
        "completed" if method == "workflow.complete" else "failed"
    )
