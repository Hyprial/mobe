"""The public configuration methods share one authority and never invoke a model."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.kernel import DaemonRequestError
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.daemon.application.actors.model_binding.test_destroy import app as app
from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from tests.daemon.cells.runtime.cell_runtime_support import authority_for
from tests.identity.agents.home.roots.lifecycle.support import (
    _OPEN_APPLICATIONS,
    _close_application,
    _isolated_environment as _isolated_environment,
)


class Provider:
    def __init__(self):
        self.models = ("qwen3.7-flash", "hy4-flash")

    def list_models(self):
        if self.models is None:
            from mobe.core.runtime.ports import ModelProviderError

            raise ModelProviderError("gateway_offline")
        return self.models


@pytest.fixture
def configured(app, request):
    from mobe.core.app.composition.cells import close_cell_runtime

    agent = app.agents.require("worker")
    close_cell_runtime(app)
    cell = Cell(
        agent.cell_id,
        "agent",
        authority_for("user:owner"),
        CellScope.owner(),
        CellBinding.subject(agent.agent_id),
        members=(CellMember(agent.uri, "harness"),),
        params={"cell.members": {agent.uri: {"kind": "pi", "model": "hy4-flash"}}},
    )
    app._cell_runtime = SimpleNamespace(
        lookup=lambda _id: cell,
        identity=SimpleNamespace(authority=cell.authority),
    )
    app.model_provider = Provider()
    request.addfinalizer(
        lambda: _close_application(app) if app in _OPEN_APPLICATIONS else None
    )
    return app, None, None, None, cell


def params(configured):
    app, _, _, _, cell = configured
    app.model_provider = Provider()
    config = {"model": "qwen3.7-flash", "harness": "pi", "mode": "headless"}
    return {"name": "worker", "operationId": "configure-next", "expectedBindingRevision": 0,
            "expectedCellRevision": cell.revision, "configuration": config}


def invoke(app, method, values, *, origin="ipc"):
    return METHOD_REGISTRY.invoke(app, "agent.model." + method, values,
                                  trusted_message_origin=origin)


def test_operator_configure_and_status_return_metadata_without_key(configured):
    app, _, _, _, cell = configured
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
    assert result["binding"]["bindingRevision"] == 1
    assert result["binding"]["configuration"]["model"] == "qwen3.7-flash"
    assert "synthetic-bound-key" not in str(result)
    assert len(calls) == 1
    assert invoke(app, "configure", request)["operation"] == result["operation"]
    assert len(calls) == 1
    status = invoke(app, "status", {"name": "worker", "operationId": "configure-next"})
    assert status["cell"]["intentMatches"] is True
    assert status["runtime"] == "not-verified"
    assert app.desired_state.load().harnesses == ()


@pytest.mark.parametrize("origin", [None, "worker", "daemon"])
def test_worker_refused_before_target_or_secrets(configured, monkeypatch, origin):
    app = configured[0]
    request = params(configured)
    monkeypatch.setattr(app.agents, "get", lambda _: pytest.fail("no target read before operator admission"))
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request, origin=origin)
    assert error.value.code == "CALLER_NOT_AUTHORIZED"


def test_foreign_agent_refused_before_secret_reads(configured, monkeypatch):
    app = configured[0]
    request = params(configured)
    original = app.agents.get
    monkeypatch.setattr(app.agents, "get", lambda name: replace(original(name), owner="foreign"))
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "TARGET_NOT_AUTHORIZED"


def test_unavailable_gateway_is_not_saved_and_agy_is_refused(configured):
    app = configured[0]
    request = params(configured)
    app.model_provider.models = None
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "SERVICE_UNAVAILABLE"
    agent = app.agents.require("worker")
    assert app.desired_state.model_binding_store.status(agent.agent_id, agent.uri).pending is None
    app.model_provider.models = ("other",)
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "TARGET_NOT_FOUND"
    request["configuration"]["harness"] = "agy"
    with pytest.raises(DaemonRequestError) as error:
        invoke(app, "configure", request)
    assert error.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("mode", ["headless", "interactive"])
@pytest.mark.parametrize("harness", ["pi", "claude", "codex"])
def test_configure_accepts_every_harness_and_mode_a_launch_accepts(configured, harness, mode):
    app, _, _, _, cell = configured

    def update(cell_id, **kwargs):
        nonlocal cell
        cell = replace(cell, params=kwargs["params"], revision=cell.revision + 1)
        return cell

    app._cell_runtime = SimpleNamespace(
        lookup=lambda _: cell, update=update, health=lambda: SimpleNamespace(source_stale=False),
        identity=SimpleNamespace(authority=cell.authority),
    )
    request = params(configured)
    request["configuration"].update(harness=harness, mode=mode)
    result = invoke(app, "configure", request)
    assert result["operation"]["phase"] == "finalized"
    saved = result["binding"]["configuration"]
    assert (saved["harness"], saved["mode"]) == (harness, mode)


@pytest.mark.parametrize("mode", ["headless", "interactive"])
def test_configure_still_refuses_agy(configured, mode):
    request = params(configured)
    request["configuration"].update(harness="agy", mode=mode)
    with pytest.raises(DaemonRequestError) as error:
        invoke(configured[0], "configure", request)
    assert error.value.code == "INVALID_ARGUMENT"


def test_status_observes_pending_without_reading_secrets_or_changing_state(configured, monkeypatch):
    app, _, _, _, cell = configured
    agent = app.agents.require("worker")
    store = app.desired_state.model_binding_store
    config = {"schemaVersion": 2, "model": "hy4-flash", "harness": "pi",
              "mode": "headless", "intentDigest": "0" * 64}
    store.prepare(agent.agent_id, agent.uri, "pending", 0, config, coordination={
        "schemaVersion": 1, "cellId": cell.cell_id, "expectedRevision": cell.revision,
        "previousIntent": {"kind": "pi", "model": "hy4-flash"}, "phase": "planned",
        "observedRevision": None,
    })
    before = app.desired_state.load()
    result = invoke(app, "status", {"name": "worker"})
    assert result["operation"]["phase"] == "prepared"
    assert result["binding"] is None
    assert app.desired_state.load() == before


def test_historical_receipt_and_current_binding_are_distinct(configured):
    app = configured[0]
    agent = app.agents.require("worker")
    store = app.desired_state.model_binding_store
    config = {"schemaVersion": 2, "model": "hy4-flash", "harness": "pi",
              "mode": "headless", "intentDigest": "0" * 64}
    op = store.prepare(agent.agent_id, agent.uri, "next", 0, config)
    store.finalize(agent.agent_id, agent.uri, "next", op.request_digest, 0)
    result = invoke(app, "status", {"name": "worker", "operationId": "next"})
    assert result["operation"]["resultBindingRevision"] == 1
    assert result["binding"]["bindingRevision"] == 1


def test_agent_create_reports_model_configuration_without_rolling_back_identity(configured):
    app = configured[0]
    cell = configured[4]

    def update(_cell_id, **kwargs):
        nonlocal cell
        cell = replace(cell, params=kwargs["params"], revision=cell.revision + 1)
        app._cell_runtime.lookup = lambda _id: cell
        return cell

    app._cell_runtime.update = update
    app._cell_runtime.health = lambda: SimpleNamespace(source_stale=False)
    result = METHOD_REGISTRY.invoke(
        app,
        "agent.create",
        {
            "name": "worker",
            "existing": "reuse",
            "modelConfiguration": {
                "model": "qwen3.7-flash",
                "harness": "pi",
                "mode": "headless",
                "operationId": "agent-create:model:configured",
            },
        },
        trusted_message_origin="ipc",
    )
    assert result["created"] is False
    assert result["modelConfiguration"]["state"] == "configured"
    assert result["modelConfiguration"]["operationId"] == "agent-create:model:configured"
    assert result["modelConfiguration"]["binding"]["configuration"]["model"] == "qwen3.7-flash"

    partial = METHOD_REGISTRY.invoke(
        app,
        "agent.create",
        {
            "name": "new-without-cell",
            "modelConfiguration": {
                "model": "qwen3.7-flash",
                "harness": "pi",
                "mode": "headless",
            },
        },
        trusted_message_origin="ipc",
    )
    assert partial["created"] is True
    assert partial["modelConfiguration"]["state"] == "failed"
    assert app.agents.require("new-without-cell") is not None

    replay = METHOD_REGISTRY.invoke(
        app,
        "agent.create",
        {
            "name": "worker",
            "existing": "reuse",
            "modelConfiguration": {
                "model": "qwen3.7-flash",
                "harness": "pi",
                "mode": "headless",
                "operationId": "agent-create:model:configured",
            },
        },
        trusted_message_origin="ipc",
    )
    assert replay["modelConfiguration"]["state"] == "configured"
    assert replay["modelConfiguration"]["operationId"] == "agent-create:model:configured"

    conflict = METHOD_REGISTRY.invoke(
        app,
        "agent.create",
        {
            "name": "worker",
            "existing": "reuse",
            "modelConfiguration": {
                "model": "hy4-flash",
                "harness": "pi",
                "mode": "headless",
                "operationId": "agent-create:model:configured",
            },
        },
        trusted_message_origin="ipc",
    )
    assert conflict["modelConfiguration"]["state"] == "failed"
    assert conflict["modelConfiguration"]["error"]["code"] == "MODEL_CONFIGURATION_CONFLICT"


def test_agent_create_keeps_partial_result_for_unexpected_model_failure(configured, monkeypatch):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    original = METHOD_REGISTRY.invoke

    def fail_model(app, method, params, **kwargs):
        if method == "agent.model.configure":
            raise ValueError("provider adapter failed")
        return original(app, method, params, **kwargs)

    monkeypatch.setattr(METHOD_REGISTRY, "invoke", fail_model)
    app = configured[0]
    result = METHOD_REGISTRY.invoke(
        app,
        "agent.create",
        {
            "name": "unexpected-failure",
            "modelConfiguration": {
                "model": "qwen3.7-flash",
                "harness": "pi",
                "mode": "headless",
                "operationId": "agent-create:model:unexpected",
            },
        },
        trusted_message_origin="ipc",
    )
    assert result["created"] is True
    assert result["modelConfiguration"] == {
        "operationId": "agent-create:model:unexpected",
        "state": "failed",
        "binding": None,
        "error": {
            "code": "DAEMON_ERROR",
            "phase": "bind",
            "reason": "configuration-failed",
        },
    }
    assert app.agents.require("unexpected-failure") is not None


def test_agent_create_reports_cancelled_model_operation_as_failed(configured, monkeypatch):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    original = METHOD_REGISTRY.invoke

    def cancelled_model(app, method, params, **kwargs):
        if method == "agent.model.configure":
            return {
                "operation": {"phase": "cancelled"},
                "binding": None,
            }
        return original(app, method, params, **kwargs)

    monkeypatch.setattr(METHOD_REGISTRY, "invoke", cancelled_model)
    result = METHOD_REGISTRY.invoke(
        configured[0],
        "agent.create",
        {
            "name": "cancelled-operation",
            "modelConfiguration": {
                "model": "qwen3.7-flash",
                "harness": "pi",
                "mode": "headless",
                "operationId": "agent-create:model:cancelled",
            },
        },
        trusted_message_origin="ipc",
    )
    assert result["modelConfiguration"]["state"] == "failed"
    assert result["modelConfiguration"]["error"]["reason"] == "operation-already-completed"


def test_agent_create_reports_failed_model_operation_as_failed(configured, monkeypatch):
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    original = METHOD_REGISTRY.invoke

    def failed_model(app, method, params, **kwargs):
        if method == "agent.model.configure":
            return {
                "operation": {"phase": "failed"},
                "binding": None,
            }
        return original(app, method, params, **kwargs)

    monkeypatch.setattr(METHOD_REGISTRY, "invoke", failed_model)
    result = METHOD_REGISTRY.invoke(
        configured[0],
        "agent.create",
        {
            "name": "failed-operation",
            "modelConfiguration": {
                "model": "qwen3.7-flash",
                "harness": "pi",
                "mode": "headless",
                "operationId": "agent-create:model:failed",
            },
        },
        trusted_message_origin="ipc",
    )
    assert result["modelConfiguration"]["state"] == "failed"
    assert result["modelConfiguration"]["error"]["reason"] == "operation-already-completed"
