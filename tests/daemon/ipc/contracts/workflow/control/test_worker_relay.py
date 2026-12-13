"""Local PAC outcomes through the bound relay and daemon registry."""

import pytest

from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from tests.daemon.identity.aliases.test_alias_input_surfaces import _workflow
from tests.daemon.workers.test_worker_relay import OTHER, frame, isolated as isolated, request
from tests.support.pac import load_authored_workflow


@pytest.mark.parametrize("method", ["workflow.complete", "workflow.fail"])
def test_worker_relay_preserves_local_outcome_and_replay(isolated, monkeypatch, method):
    _, app, relay, binding = isolated
    service = GraphWorkflowService(
        state_dir=app.state_dir, owner=app.owner, machine=app.node_id,
        sender=NullSender(), start_thread=False, load_authored=load_authored_workflow,
    )
    monkeypatch.setattr(app, "_workflow_service", service)
    try:
        graph = service.start(yaml_text=_workflow(binding.actor), sender="user:test")["graphId"]
        service._tick()
        node, = service.status(run_id=graph)["nodes"]
        params = {"graphId": graph, "nodeId": node["nodeId"], "requestId": node["requestId"],
                  "reasonRef": "evidence:outcome", "outputText": "details"}
        invalid = frame(method, {**params, "outputText": 1})
        host = request(app.socket_path, frame("worker.channel.request", binding.envelope(invalid)))
        assert host["error"]["code"] == "WORKFLOW_OUTPUT_INVALID"
        assert request(relay.socket_path, invalid)["error"] == {
            "code": "DAEMON_ERROR", "message": "Worker channel request failed",
        }
        outcome = frame(method, params)
        first = request(relay.socket_path, outcome)["result"]
        replay = request(relay.socket_path, outcome)["result"]
        assert first["actingPrincipal"] == replay["actingPrincipal"] == binding.actor
        if method == "workflow.complete":
            assert first == replay
            assert first["event"]["actor"] == binding.actor
        else:
            assert first["state"] == "failed"
            assert replay == {"ok": True, "requestId": node["requestId"], "actingPrincipal": binding.actor}
    finally:
        assert service.close()


def test_worker_relay_filters_local_owner_error(isolated, monkeypatch):
    _, app, relay, binding = isolated
    other = app.agents.get(OTHER.removeprefix("agent:test:isolated:")).uri
    service = GraphWorkflowService(
        state_dir=app.state_dir, owner=app.owner, machine=app.node_id,
        sender=NullSender(), start_thread=False, load_authored=load_authored_workflow,
    )
    monkeypatch.setattr(app, "_workflow_service", service)
    try:
        graph = service.start(yaml_text=_workflow(other), sender="user:test")["graphId"]
        service._tick()
        node, = service.status(run_id=graph)["nodes"]
        outcome = frame("workflow.complete", {
            "graphId": graph, "nodeId": node["nodeId"], "requestId": node["requestId"],
            "reasonRef": "evidence:wrong-owner",
        })
        host = request(app.socket_path, frame("worker.channel.request", binding.envelope(outcome)))
        assert host["error"]["code"] == "PAC_FLAG_NOT_OWNER"
        assert host["error"]["data"] == {"nodeId": node["nodeId"], "owner": other, "actor": binding.actor}
        assert request(relay.socket_path, outcome)["error"] == {
            "code": "DAEMON_ERROR", "message": "Worker channel request failed",
        }
    finally:
        assert service.close()
