"""The shared launch paths refuse incomplete configuration before credentials."""

from types import SimpleNamespace

import pytest

from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from mobe.core.app.application.netendpoints.endpoints import (
    compose_daemon_worker_launch,
)
from .test_destroy import app as app, prepare
from tests.identity.agents.home.roots.lifecycle.support import (
    _isolated_environment as _isolated_environment,
)


@pytest.mark.parametrize("state", ["cleanup", "prepared"])
@pytest.mark.parametrize("method", ["agent.start", "lifecycle.start", "composition"])
def test_incomplete_binding_refuses_before_launch_or_credential_resolution(
    app, monkeypatch, state, method
):
    import mobe.identity as identity

    agent = app.agents.require("worker")
    if state == "cleanup":
        app.desired_state.model_binding_store.mark_cleanup(
            agent.agent_id, agent.entity_token, "destroy"
        )
    else:
        prepare(app, agent)
    calls = []

    def unexpected(*args, **kwargs):
        calls.append("credential-resolution")
        raise AssertionError("must refuse before credential resolution")

    monkeypatch.setattr(identity, "compose_worker_child_launch", unexpected)
    with pytest.raises(DaemonRequestError) as error:
        if method == "composition":
            compose_daemon_worker_launch(
                registry=app._agent_registry,
                mobe_home=app.mobe_home,
                spec=HarnessLaunchSpec("pi", "worker", True),
                channel=SimpleNamespace(),
                environ={},
                app=app,
            )
        elif method == "agent.start":
            app._ipc_agent_start({"name": "worker", "harness": "pi"})
        else:
            app._ipc_lifecycle_start(
                "lifecycle.start",
                {"name": "worker", "provider": "pi", "headless": True},
            )
    assert error.value.code == "MODEL_CONFIGURATION_INCOMPLETE"
    assert error.value.data["reason"] == (
        "destroy-cleanup-pending" if state == "cleanup" else "operation-in-progress"
    )
    assert calls == []


def test_pending_binding_refusal_survives_real_ipc(app):
    from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix

    prepare(app, app.agents.require("worker"))
    response = _wire_af_unix(app, "agent.start", {"name": "worker", "harness": "pi"})
    assert "result" not in response
    assert response["error"]["code"] == "MODEL_CONFIGURATION_INCOMPLETE"
    assert response["error"]["data"] == {"phase": "bind", "reason": "operation-in-progress"}


def _launch(app, method):
    if method == "composition":
        return compose_daemon_worker_launch(
            registry=app._agent_registry,
            mobe_home=app.mobe_home,
            spec=HarnessLaunchSpec("pi", "worker", True),
            channel=SimpleNamespace(),
            environ={},
            app=app,
        )
    if method == "agent.start":
        return app._ipc_agent_start({"name": "worker", "harness": "pi"})
    return app._ipc_lifecycle_start(
        "lifecycle.start", {"name": "worker", "provider": "pi", "headless": True}
    )


def _missing_binding_data(binding_revision):
    return {
        "phase": "bind",
        "reason": "binding-missing",
        "nextSteps": [
            "mobe agent model status worker",
            "mobe agent model configure worker --model <model> "
            f"--binding-revision {binding_revision} --cell-revision <cell-revision> "
            "--operation-id <new-operation-id>",
        ],
    }


@pytest.mark.parametrize("binding", ["none", "legacy"])
@pytest.mark.parametrize("method", ["agent.start", "lifecycle.start", "composition"])
def test_member_without_logical_binding_is_refused_before_credentials(
    app, monkeypatch, binding, method
):
    import mobe.identity as identity

    agent = app.agents.require("worker")
    if binding == "legacy":
        pending = prepare(app, agent)
        app.desired_state.model_binding_store.finalize(
            agent.agent_id, agent.uri, "op-1", pending.request_digest, 0
        )
    calls = []

    def unexpected(*args, **kwargs):
        calls.append("credential-resolution")
        raise AssertionError("must refuse before credential resolution")

    monkeypatch.setattr(identity, "compose_worker_child_launch", unexpected)
    with pytest.raises(DaemonRequestError) as error:
        _launch(app, method)
    assert error.value.code == "MODEL_CONFIGURATION_INCOMPLETE"
    assert error.value.data == _missing_binding_data(1 if binding == "legacy" else 0)
    assert calls == []


def test_missing_binding_refusal_survives_real_ipc(app):
    from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix

    response = _wire_af_unix(app, "agent.start", {"name": "worker", "harness": "pi"})
    assert "result" not in response
    assert response["error"]["code"] == "MODEL_CONFIGURATION_INCOMPLETE"
    assert response["error"]["data"] == _missing_binding_data(0)


def test_a_configured_member_is_admitted_with_its_pinned_binding(app):
    from mobe.core.app.application.model_binding.admission import pin
    from tests.support.model_binding import TEST_MODEL, bind_model

    result = bind_model(app, "worker")
    pinned = pin(app, HarnessLaunchSpec("pi", "worker", True))
    assert pinned.model == TEST_MODEL
    assert pinned.model_binding == {
        "bindingRef": result["binding"]["bindingRef"],
        "bindingRevision": result["binding"]["bindingRevision"],
    }


def test_agent_start_declares_the_missing_binding_refusal():
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    declared = [
        error.data_schema
        for error in METHOD_REGISTRY.get("agent.start").spec.errors
        if error.code == "MODEL_CONFIGURATION_INCOMPLETE"
    ]
    assert len(declared) == 1
    schema = declared[0]
    assert "binding-missing" in schema["properties"]["reason"]["enum"]
    assert schema["properties"]["nextSteps"] == {
        "type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1,
    }
