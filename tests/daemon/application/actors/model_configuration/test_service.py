"""The public configuration methods share one authority and never invoke a model."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.kernel import DaemonRequestError
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.daemon.application.actors.model_binding.test_saved_model import configured as configured
from tests.daemon.application.actors.model_binding.test_destroy import app as app
from tests.identity.agents.home.roots.lifecycle.support import _isolated_environment as _isolated_environment


def params(configured):
    app, _, _, cell = configured
    agent = app.agents.require("worker")
    current = app.desired_state.model_binding_store.status(agent.agent_id, agent.uri).binding
    config = {"harness": current.configuration.harness, "model": "group/other"}
    return {"name": "worker", "operationId": "configure-next", "expectedBindingRevision": 1,
            "expectedCellRevision": cell.revision, "configuration": config}


def invoke(app, method, values, *, origin="ipc"):
    return METHOD_REGISTRY.invoke(app, "agent.model." + method, values,
                                  trusted_message_origin=origin)


def test_operator_configure_and_status_return_metadata(configured):
    app, _, _, cell = configured
    calls = []

    def update(cell_id, **kwargs):
        nonlocal cell
        assert kwargs["expect_revision"] == cell.revision
        cell = replace(cell, params=kwargs["params"], revision=cell.revision + 1)
        calls.append(cell_id)
        return cell

    app._cell_runtime = SimpleNamespace(
        lookup=lambda _: cell, update=update, health=lambda: SimpleNamespace(source_stale=False),
        identity=SimpleNamespace(authority=cell.authority),
    )
    request = params(configured)
    result = invoke(app, "configure", request)
    assert result["operation"]["phase"] == "finalized"
    assert result["binding"]["bindingRevision"] == 2
    assert result["binding"]["configuration"]["model"] == "group/other"
    assert len(calls) == 1
    assert invoke(app, "configure", request)["operation"] == result["operation"]
    assert len(calls) == 1
    status = invoke(app, "status", {"name": "worker", "operationId": "configure-next"})
    assert status["cell"]["intentMatches"] is True
    assert status["runtime"] == "not-verified"
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("origin", [None, "worker", "daemon"])
def test_worker_refused_before_target_reads(configured, monkeypatch, origin):
    app = configured[0]
    request = params(configured)
    monkeypatch.setattr(app.agents, "get", lambda _: pytest.fail("no target read before operator admission"))
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request, origin=origin)
    assert error.value.code == "LOCAL_OPERATOR_REQUIRED"


def test_foreign_agent_refused(configured, monkeypatch):
    app = configured[0]
    request = params(configured)
    original = app.agents.get
    monkeypatch.setattr(app.agents, "get", lambda name: replace(original(name), owner="foreign"))
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "TARGET_NOT_AUTHORIZED"


def test_missing_model_is_not_saved_and_unsupported_program_is_explicit(configured):
    app = configured[0]
    request = params(configured)
    app.model_provider.models = ("group/work",)
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "TARGET_NOT_FOUND"
    agent = app.agents.require("worker")
    assert app.desired_state.model_binding_store.status(agent.agent_id, agent.uri).pending is None
    request["configuration"]["harness"] = "agy"
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "INVALID_ARGUMENT"


def test_status_observes_pending_without_changing_state(configured):
    app, _, _, cell = configured
    agent = app.agents.require("worker")
    store = app.desired_state.model_binding_store
    config = store.status(agent.agent_id, agent.uri).binding.configuration.to_json()
    store.prepare(agent.agent_id, agent.uri, "pending", 1, config, coordination={
        "schemaVersion": 1, "cellId": cell.cell_id, "expectedRevision": cell.revision,
        "previousIntent": {"kind": "pi", "model": "group/work"}, "phase": "planned",
        "observedRevision": None,
    })
    before = app.desired_state.load()
    result = invoke(app, "status", {"name": "worker"})
    assert result["operation"]["phase"] == "prepared"
    assert result["binding"]["bindingRevision"] == 1
    assert app.desired_state.load() == before


def test_historical_receipt_and_current_binding_are_distinct(configured):
    app = configured[0]
    agent = app.agents.require("worker")
    store = app.desired_state.model_binding_store
    config = store.status(agent.agent_id, agent.uri).binding.configuration.to_json()
    op = store.prepare(agent.agent_id, agent.uri, "next", 1, config)
    store.finalize(agent.agent_id, agent.uri, "next", op.request_digest, 1)
    result = invoke(app, "status", {"name": "worker", "operationId": "configure"})
    assert result["operation"]["resultBindingRevision"] == 1
    assert result["binding"]["bindingRevision"] == 2
