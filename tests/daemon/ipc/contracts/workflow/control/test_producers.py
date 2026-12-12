"""Real workflow producers through the registry and existing router."""

import pytest
import yaml

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.identity.aliases.test_alias_input_surfaces import _ambiguous_resolver, _workflow
from tests.support.golden.app import BETA, OWNER_USER, golden_daemon as golden_daemon


def document(task="review"):
    return yaml.safe_dump({"version": 2, "name": "review", "nodes": [
        {"id": "review", "role": "review", "owner": BETA, "task": task}
    ]})


def invoke(app, method, params, registered):
    if registered:
        return METHOD_REGISTRY.invoke(app, method, params)
    return app.handle(method, params)


@pytest.mark.parametrize("registered", [False, True], ids=["legacy", "registry"])
def test_real_matrix_resolution_and_invalid_tier(golden_daemon, registered):
    app = golden_daemon().app
    result = invoke(app, "dispatch.matrix.resolve", {"tier": "fast", "name": "worker"}, registered)
    assert result["ok"] is True
    with pytest.raises(DaemonRequestError) as caught:
        invoke(app, "dispatch.matrix.resolve", {"tier": "invalid", "name": "worker"}, registered)
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT


@pytest.mark.parametrize("registered", [False, True], ids=["legacy", "registry"])
def test_start_operation_replay_and_conflict(golden_daemon, registered):
    daemon = golden_daemon()
    daemon.enable_workflows()
    params = {"actor": OWNER_USER, "yaml": document(), "operationKey": "b5a-operation"}
    first = invoke(daemon.app, "workflow.start", params, registered)
    replay = invoke(daemon.app, "workflow.start", params, registered)
    assert first["runId"] == replay["runId"]
    assert first["actingPrincipal"] == replay["actingPrincipal"] == OWNER_USER
    with pytest.raises(DaemonRequestError) as caught:
        invoke(daemon.app, "workflow.start", {**params, "yaml": document("changed")}, registered)
    assert caught.value.code == "WORKFLOW_OPERATION_CONFLICT"


@pytest.mark.parametrize("registered", [False, True], ids=["legacy", "registry"])
def test_real_plan_success(golden_daemon, registered):
    app = golden_daemon().app
    result = invoke(app, "workflow.plan", {"actor": OWNER_USER, "yaml": document()}, registered)
    assert result["ok"] is True
    assert isinstance(result["plan"], dict)


@pytest.mark.parametrize("registered", [False, True], ids=["legacy", "registry"])
def test_plan_schema_error_preserves_producer_code_and_data(golden_daemon, registered):
    app = golden_daemon().app
    with pytest.raises(DaemonRequestError) as caught:
        invoke(app, "workflow.plan", {"actor": OWNER_USER, "yaml": "version: 2\nnodes: []\n"}, registered)
    assert caught.value.code == "WORKFLOW_SCHEMA_ERROR"
    assert caught.value.data is None


@pytest.mark.parametrize("registered", [False, True], ids=["legacy", "registry"])
@pytest.mark.parametrize("method", ["workflow.worker.stop", "workflow.worker.restart", "workflow.start", "workflow.complete", "workflow.fail"])
def test_service_unavailable_error_is_preserved(golden_daemon, method, registered):
    app = golden_daemon().app
    with pytest.raises(DaemonRequestError) as caught:
        invoke(app, method, {"actor": OWNER_USER}, registered)
    assert caught.value.code == ipc_errors.WORKFLOW_UNAVAILABLE


@pytest.mark.parametrize("registered", [False, True], ids=["legacy", "registry"])
def test_remote_service_unavailable_error_is_preserved(golden_daemon, registered):
    app = golden_daemon().app
    with pytest.raises(DaemonRequestError) as caught:
        invoke(app, "workflow.remote.current", {"messageId": "missing"}, registered)
    assert caught.value.code == "WORKFLOW_REMOTE_UNAVAILABLE"


@pytest.mark.parametrize("method", ["workflow.worker.stop", "workflow.worker.restart"])
def test_worker_rejects_unverified_identity_before_service_side_effect(golden_daemon, method):
    daemon = golden_daemon()
    daemon.enable_workflows()
    with pytest.raises(DaemonRequestError) as legacy:
        daemon.app.handle(method, {"actor": BETA, "sessionRef": "bad", "graphId": "g", "actorName": "worker"})
    with pytest.raises(DaemonRequestError) as migrated:
        METHOD_REGISTRY.invoke(daemon.app, method, {"actor": BETA, "sessionRef": "bad", "graphId": "g", "actorName": "worker"})
    assert (migrated.value.code, migrated.value.data) == (legacy.value.code, legacy.value.data)


@pytest.mark.parametrize("method", ["workflow.start", "workflow.plan"])
def test_workflow_admission_preserves_alias_and_sender_payloads(golden_daemon, monkeypatch, method):
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    monkeypatch.setattr(app, "_alias_resolver", _ambiguous_resolver())
    cases = (
        (_workflow("agent:op:node-1:bar"), ipc_errors.AMBIGUOUS_TARGET,
         {"alias": "bar", "kind": "agent", "candidates": ["a.first", "a.second"]}),
        (_workflow("agent:op:node-1:ghost"), ipc_errors.SENDER_UNRESOLVED,
         {"sender": "agent:op:node-1:ghost"}),
        (_workflow(BETA, escalate_to="agent:op:node-1:ghost"), ipc_errors.TARGET_UNRESOLVED,
         {"alias": "ghost", "kind": "agent"}),
    )
    for raw, code, data in cases:
        params = {"actor": OWNER_USER, "yaml": raw}
        with pytest.raises(DaemonRequestError) as caught:
            app.handle(method, params)
        assert (caught.value.code, caught.value.data) == (code, data)


@pytest.mark.parametrize("method", ["workflow.start", "workflow.plan"])
def test_workflow_admission_preserves_retired_address_hint(golden_daemon, method):
    daemon = golden_daemon(id_form=True)
    daemon.enable_workflows()
    app = daemon.app
    agent = next(agent for agent in app.agents.list() if agent.actor == "beta")
    with pytest.raises(DaemonRequestError) as caught:
        app.handle(method, {"actor": OWNER_USER, "yaml": _workflow(BETA)})
    assert caught.value.code == ipc_errors.AGENT_ADDRESS_RETIRED
    assert caught.value.data == {"target": BETA, "address": agent.uri, "agentId": agent.agent_id}


@pytest.mark.parametrize(("actor", "cause"), [
    (BETA, ipc_errors.CALLER_NOT_AUTHORIZED),
    ("bad:actor", ipc_errors.INVALID_ARGUMENT),
])
def test_workflow_plan_preserves_principal_refusal_cause(golden_daemon, actor, cause):
    app = golden_daemon().app
    with pytest.raises(DaemonRequestError) as caught:
        app.handle("workflow.plan", {"actor": actor, "sessionRef": "bad", "yaml": document()})
    assert (caught.value.code, caught.value.data) == ("PAC_PRINCIPAL_UNVERIFIED", {"cause": cause})


@pytest.mark.parametrize(("code", "data"), [
    (ipc_errors.AMBIGUOUS_TARGET, {"alias": "bar", "kind": "agent", "target": BETA,
                                  "candidates": ["a.first", "a.second"]}),
    (ipc_errors.TARGET_UNRESOLVED, {"alias": "ghost", "kind": "agent", "target": BETA}),
    ("PAC_PRINCIPAL_UNVERIFIED", {"cause": "unexpected"}),
])
def test_workflow_plan_rejects_wrong_structured_error_data(golden_daemon, monkeypatch, code, data):
    app = golden_daemon().app

    def invalid(_params):
        raise DaemonRequestError(code, "invalid producer error", data)

    monkeypatch.setattr(app, "_ipc_workflow_plan", invalid)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "workflow.plan", {"actor": OWNER_USER, "yaml": document()})
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_invalid_result_is_rejected(golden_daemon, monkeypatch):
    app = golden_daemon().app
    monkeypatch.setattr(app, "_ipc_dispatch_matrix_resolve", lambda params: "invalid-result")
    with pytest.raises(DaemonRequestError) as invalid:
        METHOD_REGISTRY.invoke(app, "dispatch.matrix.resolve", {"tier": "fast", "name": "worker"})
    assert invalid.value.code == ipc_errors.DAEMON_ERROR


def test_undeclared_error_is_rejected(golden_daemon, monkeypatch):
    app = golden_daemon().app

    def raise_unrelated(params):
        raise DaemonRequestError("UNRELATED_B5A_ERROR", "unexpected")

    monkeypatch.setattr(app, "_ipc_dispatch_matrix_resolve", raise_unrelated)
    with pytest.raises(DaemonRequestError) as undeclared:
        METHOD_REGISTRY.invoke(app, "dispatch.matrix.resolve", {"tier": "fast", "name": "worker"})
    assert undeclared.value.code == ipc_errors.DAEMON_ERROR


def test_invalid_error_data_is_rejected(golden_daemon, monkeypatch):
    app = golden_daemon().app

    def raise_invalid_data(params):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "invalid", {"unexpected": "marker"})

    monkeypatch.setattr(app, "_ipc_dispatch_matrix_resolve", raise_invalid_data)
    with pytest.raises(DaemonRequestError) as invalid:
        METHOD_REGISTRY.invoke(app, "dispatch.matrix.resolve", {"tier": "fast", "name": "worker"})
    assert invalid.value.code == ipc_errors.DAEMON_ERROR
    assert "marker" not in str(invalid.value)
