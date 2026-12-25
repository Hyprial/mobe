"""Agent deletion confirms the previewed incarnation through the real application."""

from __future__ import annotations

import json

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.agent.destroy import examples as destroy_examples
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.identity.agents.home.roots.lifecycle.support import (
    _application,
    _isolated_environment as _isolated_environment,
)


@pytest.fixture
def app(tmp_path):
    application = _application(tmp_path)
    application.handle("agent.create", {"name": "worker"})
    return application


def call(app, method, params):
    return app.handle(method, params, _trusted_message_origin="ipc")


def test_preview_and_execute_are_registered_http_methods():
    for name, mode in (("agent.destroy.preview", "preview"), ("agent.destroy", "execute")):
        bound = METHOD_REGISTRY.get(name)
        assert bound is not None
        assert bound.spec.http_exposed
        assert bound.spec.confirmation == mode
    execute = METHOD_REGISTRY.get("agent.destroy").spec
    assert set(execute.params_schema["properties"]) == {"operationId"}
    assert execute.params_schema["additionalProperties"] is False
    assert execute.retry == "never"


def test_preview_does_not_delete_and_confirmation_replays_once(app, monkeypatch):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    assert preview["operationId"]
    assert preview["expiresAt"]
    assert preview["summary"]
    assert preview["workspace"]["exists"] is True
    assert app.agents.get("worker") is not None
    original = app._destroy_agent
    effects = []

    def destroy(*args, **kwargs):
        effects.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(app, "_destroy_agent", destroy)
    params = {"operationId": preview["operationId"]}
    result = call(app, "agent.destroy", params)
    assert result["destroyed"] is True
    assert app.agents.get("worker") is None
    assert call(app, "agent.destroy", params) == result
    assert len(effects) == 1
    (record,) = app.agents.cell_cleanups()
    assert record.reason == "destroyed" and app.agents.cleanup_current(record)


@pytest.mark.parametrize("params", [{"name": "worker"}, {"operationId": "unknown", "name": "worker"}])
def test_name_execute_and_parameter_replacement_have_no_effect(app, params):
    with pytest.raises(DaemonRequestError) as rejected:
        call(app, "agent.destroy", params)
    assert rejected.value.code == "INVALID_ARGUMENT"
    assert app.agents.get("worker") is not None


def test_unknown_operation_has_no_effect(app):
    with pytest.raises(DaemonRequestError) as rejected:
        call(app, "agent.destroy", {"operationId": "unknown"})
    assert rejected.value.code == "PREVIEW_UNKNOWN"
    assert app.agents.get("worker") is not None


def test_changed_incarnation_refuses_old_preview(app, monkeypatch):
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    app._agent_registry.rotate_secret_authority("worker")
    effects = []
    monkeypatch.setattr(app, "_stop_agent_runtime", lambda *a, **kw: effects.append("stop"))
    with pytest.raises(DaemonRequestError) as rejected:
        call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert rejected.value.code == "PREVIEW_STALE"
    assert effects == []
    assert app.agents.get("worker") is not None


def test_worker_relay_cannot_gain_destroy_access():
    from mobe.kernel.impl.contracts.channels.worker_channel import (
        WorkerBinding, WorkerChannelError, bound_request,
    )

    binding = WorkerBinding("agent:owner:node:worker", "session", "epoch")
    for method in ("agent.destroy.preview", "agent.destroy"):
        with pytest.raises(WorkerChannelError) as rejected:
            bound_request({"version": 1, "method": method, "params": {}}, binding)
        assert rejected.value.code == "METHOD_NOT_FOUND"


def test_expired_preview_does_not_stop_agent(app, monkeypatch):
    clock = [1000]
    monkeypatch.setattr(app._agent_destroy_previews, '_now_ms', lambda: clock[0])
    preview = call(app, 'agent.destroy.preview', {'name': 'worker'})
    clock[0] = preview['expiresAt']
    with pytest.raises(DaemonRequestError) as refused:
        call(app, 'agent.destroy', {'operationId': preview['operationId']})
    assert refused.value.code == 'PREVIEW_EXPIRED'
    assert app.agents.get('worker') is not None


@pytest.mark.parametrize('change', ['adapter-binding', 'routine'])
def test_changed_dependencies_require_new_preview(app, monkeypatch, change):
    from tests.support.identity.cell_runtime import RegistryCellRuntime

    preview = call(app, 'agent.destroy.preview', {'name': 'worker'})
    if change == 'adapter-binding':
        cells = RegistryCellRuntime(app.agents)
        cells.bound[app.agents.require('worker').cell_id] = ('lark-isolated-test',)
        monkeypatch.setattr(app._cell_runtime, 'lookup', cells.lookup)
    else:
        monkeypatch.setattr(app, 'routines_bound_to', lambda actor: [{'name': 'new', 'registrationId': 'r1'}])
    effects = []
    monkeypatch.setattr(app, '_stop_agent_runtime', lambda *a, **kw: effects.append('stop'))
    with pytest.raises(DaemonRequestError) as refused:
        call(app, 'agent.destroy', {'operationId': preview['operationId']})
    assert refused.value.code == 'PREVIEW_STALE'
    assert effects == []
    assert app.agents.get('worker') is not None


def test_claimed_failure_replays_without_repeating_effect(app, monkeypatch):
    preview = call(app, 'agent.destroy.preview', {'name': 'worker'})
    effects = []

    def stop(*args, **kwargs):
        effects.append('stop')
        raise DaemonRequestError('SUBMIT_OUTCOME_UNKNOWN', 'isolated failure')

    monkeypatch.setattr(app, '_stop_agent_runtime', stop)
    for _ in range(2):
        with pytest.raises(DaemonRequestError) as failed:
            call(app, 'agent.destroy', {'operationId': preview['operationId']})
        assert failed.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
    assert effects == ['stop']
    assert app._agent_destroy_previews._records[preview['operationId']].completed


def test_gui_confirmation_is_bound_to_admitted_view(app):
    from mobe.core.app.application.onboarding import admitted_onboarding_context
    from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface

    def context(view):
        return CallContext(Surface('home', 'control', view, 'generation'), 'serving', 'local-gui')

    with admitted_onboarding_context(context('one')):
        preview = call(app, 'agent.destroy.preview', {'name': 'worker'})
    with admitted_onboarding_context(context('two')):
        with pytest.raises(DaemonRequestError) as refused:
            call(app, 'agent.destroy', {'operationId': preview['operationId']})
    assert refused.value.code == 'PREVIEW_STALE'
    assert app.agents.get('worker') is not None


@pytest.mark.parametrize('origin,identity,code', [
    ('worker', {}, 'LOCAL_OPERATOR_REQUIRED'), ('mobile', {}, 'LOCAL_OPERATOR_REQUIRED'),
    ('ipc', {'actor': 'worker'}, 'INVALID_ARGUMENT'), ('ipc', {'sessionRef': 'fake'}, 'INVALID_ARGUMENT'),
])
def test_other_origins_and_undeclared_identity_cannot_preview(app, origin, identity, code):
    with pytest.raises(DaemonRequestError) as refused:
        app.handle('agent.destroy.preview', {'name': 'worker', **identity}, _trusted_message_origin=origin)
    assert refused.value.code == code
    assert app.agents.get('worker') is not None


@pytest.mark.parametrize("name", ["agent.destroy.preview", "agent.destroy"])
def test_destroy_declares_the_routine_and_address_refusals(name: str) -> None:
    """A deletion that cannot read its scheduled tasks, or whose target no longer resolves, is declared."""
    spec = METHOD_REGISTRY.get(name).spec
    declared = {error.code for error in spec.errors}
    assert {
        ipc_errors.ROUTINE_UNAVAILABLE,
        ipc_errors.AGENT_EXISTS,
        ipc_errors.TARGET_UNRESOLVED,
    } <= declared
    examples = next(item for item in destroy_examples.EXAMPLES if item.method == name)
    unavailable = next(
        case for case in examples.cases
        if case.error is not None and case.error.code == ipc_errors.ROUTINE_UNAVAILABLE
    )
    assert unavailable.kind == "domain-error" and unavailable.error.data is None


@pytest.mark.parametrize("stage", ["preview", "confirmation", "cleanup"])
def test_destroy_projects_routine_unavailable(app, monkeypatch, tmp_path, stage):
    def request(method, params):
        frame = {"version": 1, "id": "routine-check", "method": method, "params": params}
        return app._response(json.dumps(frame).encode())

    agent = {"name": "worker"}
    method = "agent.destroy.preview"
    params = agent
    if stage != "preview":
        preview = request(method, agent)["result"]
        method = "agent.destroy"
        params = {"operationId": preview["operationId"]}
    list_routines = app.routines_bound_to_agent

    def unavailable(bound_agent):
        if stage == "cleanup" and app.agents.find_destroy_plan("worker") is None:
            return list_routines(bound_agent)
        raise OSError(f"cannot read {tmp_path / 'private-routines.sqlite3'} mode 0640")

    with monkeypatch.context() as fault:
        fault.setattr(app, "routines_bound_to_agent", unavailable)
        failure = request(method, params)["error"]
        assert failure == {
            "code": ipc_errors.ROUTINE_UNAVAILABLE,
            "message": "Agent deletion did not complete; inspect the Agent before a new preview",
        }

    assert app.agents.current("worker") is not None
    planned = app.agents.find_destroy_plan("worker")
    if stage != "cleanup":
        assert planned is None
        return
    assert planned is not None
    assert (planned[0].step, planned[0].last_error) == ("2", "Deletion stopped at step 2")
    resume = request("agent.destroy.preview", agent)["result"]
    assert resume["workspace"]["path"]
    assert resume["summary"] == (
        "Continue this deletion. Remaining work will be checked again. The previous attempt stopped at step 2."
    )
    done = request("agent.destroy", {"operationId": resume["operationId"]})["result"]
    assert done["destroyed"] is True
    assert done["workspace"]["path"] == resume["workspace"]["path"]
    assert app.agents.find_destroy_plan("worker") is None


def test_directory_revision_reports_deleting_after_revocation(app, monkeypatch):
    from mobe.core.app.application.model_binding import cleanup
    from tests.daemon.agent_directory.support import directory

    agent = app.agents.require("worker")

    def interrupted(*args):
        raise OSError("model purge interrupted")

    with directory(app) as frames:
        preview = call(app, "agent.destroy.preview", {"name": "worker"})
        with monkeypatch.context() as fault:
            fault.setattr(cleanup, "purge_deleted", interrupted)
            with pytest.raises(DaemonRequestError):
                call(app, "agent.destroy", {"operationId": preview["operationId"]})
        assert app.agents.current("worker") is None
        assert frames.count() >= 1
        rows = call(app, "agent.list", {})["agents"]
        assert [(row["agentId"], row["status"]) for row in rows] == [(agent.agent_id, "deleting")]

        preview = call(app, "agent.destroy.preview", {"name": "worker"})
        assert call(app, "agent.destroy", {"operationId": preview["operationId"]})["destroyed"]
        assert frames.count() >= 1
        assert call(app, "agent.list", {})["agents"] == []
