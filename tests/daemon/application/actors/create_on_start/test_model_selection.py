"""Logical model selection when a request creates the agent (design 2026-12-08 §3.2 item 8).

A harness member starts only with a logical model binding, so a request that
creates an agent with a harness must name the model: ``agent.create`` with a
``harness`` and ``agent.start`` creating its agent both pass
``modelConfiguration`` through one validation function, and refuse with
``INVALID_ARGUMENT`` before any agent exists when it is missing or names a
different harness.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.edge.api.request_catalog.agent import lifecycle as catalog
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import rig as rig
from tests.support.model_binding import TEST_MODEL, create_bound, install_gateway


def _selection(harness: str = "claude", mode: str = "headless") -> dict[str, str]:
    return {"harness": harness, "mode": mode, "model": TEST_MODEL}


def _refused(app: Any, method: str, params: dict[str, Any]) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(method, params)
    return refused.value


@pytest.mark.parametrize("method", ["agent.create", "agent.start"])
def test_a_new_agent_with_a_harness_and_no_model_is_refused_before_it_exists(rig: Any, method: str) -> None:
    app, launcher = rig
    install_gateway(app)

    error = _refused(app, method, {"name": "foo", "harness": "claude", "cwd": app.test_workspace})

    assert error.code == "INVALID_ARGUMENT"
    assert app.agents.get("foo") is None
    assert launcher.launches == []


@pytest.mark.parametrize("method", ["agent.create", "agent.start"])
def test_a_model_for_another_harness_is_refused_before_the_agent_exists(rig: Any, method: str) -> None:
    app, launcher = rig
    install_gateway(app)

    error = _refused(app, method, {
        "name": "foo", "harness": "claude", "cwd": app.test_workspace,
        "modelConfiguration": _selection("pi"),
    })

    assert error.code == "INVALID_ARGUMENT"
    assert app.agents.get("foo") is None
    assert launcher.launches == []


@pytest.mark.parametrize("method", ["agent.create", "agent.start"])
def test_a_caller_the_model_configure_admission_refuses_creates_no_agent(rig: Any, method: str) -> None:
    app, launcher = rig
    install_gateway(app)

    error = _refused(app, method, {
        "name": "foo", "harness": "claude", "cwd": app.test_workspace,
        "modelConfiguration": _selection(),
    })

    assert error.code == "CALLER_NOT_AUTHORIZED"
    assert app.agents.get("foo") is None
    assert launcher.launches == []


def test_a_lifecycle_start_of_an_unregistered_name_is_refused_without_creating_it(rig: Any) -> None:
    app, launcher = rig
    install_gateway(app)

    error = _refused(app, "lifecycle.start", {
        "provider": "claude", "name": "ghost", "headless": True, "cwd": app.test_workspace,
    })

    assert error.code == "MODEL_CONFIGURATION_INCOMPLETE"
    assert error.data["phase"] == "bind" and error.data["reason"] == "binding-missing"
    assert any(step.startswith("mobe agent create --name ghost ") and "--model <model>" in step
               for step in error.data["nextSteps"])
    assert app.agents.get("ghost") is None
    assert launcher.launches == []


@pytest.mark.parametrize(("method", "expected"), [
    ("agent.create", "INVALID_ARGUMENT"), ("agent.start", "INVALID_ARGUMENT"),
    ("lifecycle.start", "MODEL_CONFIGURATION_INCOMPLETE"),
])
def test_unbound_jev_is_refused_before_start(rig, method, expected):
    app, launcher = rig
    kind = {"provider": "jev", "headless": True} if method == "lifecycle.start" else {"harness": "jev"}
    error = _refused(app, method, {"name": "caller", "cwd": app.test_workspace, **kind})
    assert error.code == expected
    assert app.agents.get("caller") is None and not launcher.launches


def test_jev_starts_with_the_configured_decision_model(rig):
    app, launcher = rig
    model = "typesafe/jev-latest"
    install_gateway(app).probe_decision_model = lambda selected: None
    result = app.handle("agent.start", {
        "name": "caller", "harness": "jev", "cwd": app.test_workspace,
        "modelConfiguration": {"harness": "jev", "mode": "headless", "model": model},
    }, _trusted_message_origin="ipc")
    assert result["ok"]
    spec = launcher.launches[0][0]
    assert spec.model == model and spec.model_binding["bindingRevision"] == 1


@pytest.mark.parametrize("method", ["lifecycle.start", "agent.start"])
def test_a_jev_resume_is_still_refused(rig: Any, method: str) -> None:
    app, launcher = rig
    install_gateway(app).probe_decision_model = lambda selected: None
    create_bound(app, "caller", harness="jev", model="typesafe/jev-latest", cwd=app.test_workspace)
    params = (
        {"provider": "jev", "name": "caller", "headless": True, "cwd": app.test_workspace, "sessionRef": "s"}
        if method == "lifecycle.start"
        else {"name": "caller", "harness": "jev", "cwd": app.test_workspace, "sessionRef": "s"}
    )

    error = _refused(app, method, params)

    assert error.code == "INVALID_ARGUMENT"
    assert launcher.launches == []


def test_a_start_that_creates_the_agent_binds_and_launches_its_member(rig: Any) -> None:
    app, launcher = rig
    install_gateway(app)

    started = app.handle("agent.start", {
        "name": "foo", "harness": "claude", "cwd": app.test_workspace,
        "modelConfiguration": _selection(),
    }, _trusted_message_origin="ipc")

    assert started["ok"] is True
    assert len(launcher.launches) == 1
    spec = next(spec for spec in app.desired_state.load().harnesses if spec.name == "foo")
    assert spec.harness == "claude" and spec.model == TEST_MODEL
    assert spec.model_binding is not None


def test_a_start_of_a_bound_agent_needs_no_model_again(rig: Any) -> None:
    app, launcher = rig
    create_bound(app, "foo", harness="claude", cwd=app.test_workspace)

    started = app.handle("agent.start", {"name": "foo", "harness": "claude", "cwd": app.test_workspace})

    assert started["ok"] is True
    assert len(launcher.launches) == 1


@pytest.mark.parametrize("method", ["agent.create", "agent.start"])
def test_create_and_start_share_one_validation_function(rig: Any, method: str, monkeypatch: Any) -> None:
    app, launcher = rig
    install_gateway(app)
    seen: list[str] = []

    def refuse(params: Any, **_: Any) -> None:
        seen.append(params["name"])
        raise DaemonRequestError("INVALID_ARGUMENT", "probe")

    monkeypatch.setattr(catalog, "require_model_selection", refuse)

    error = _refused(app, method, {
        "name": "foo", "harness": "claude", "cwd": app.test_workspace,
        "modelConfiguration": _selection(),
    })

    assert error.code == "INVALID_ARGUMENT" and str(error) == "probe"
    assert seen == ["foo"]
    assert app.agents.get("foo") is None


@pytest.mark.parametrize('method', ['agent.create', 'agent.start'])
def test_gateway_refusal_survives_creation_and_start_without_launch(rig, method):
    from mobe.core.runtime.ports import ModelProviderError

    app, launcher = rig
    calls = []
    model = 'typesafe/not-registered'

    def probe(selected):
        calls.append(selected)
        raise ModelProviderError('decision_refused', gateway_status=400)

    install_gateway(app).probe_decision_model = probe
    params = {'name': 'decider', 'harness': 'jev', 'cwd': app.test_workspace,
              'modelConfiguration': {'harness': 'jev', 'mode': 'headless', 'model': model}}
    if method == 'agent.start':
        with pytest.raises(DaemonRequestError) as refused:
            app.handle(method, params, _trusted_message_origin='ipc')
        error = {'code': refused.value.code, **refused.value.data}
    else:
        result = app.handle(method, params, _trusted_message_origin='ipc')['modelConfiguration']
        assert result['state'] == 'failed' and result['binding'] is None
        error = result['error']
    assert error == {'code': 'SERVICE_UNAVAILABLE', 'phase': 'validate', 'reason': 'gateway-refused', 'gatewayStatus': 400}
    assert calls == [model] and not launcher.launches


def test_existing_jev_rejects_a_create_time_selection(rig):
    app, launcher = rig
    model = "typesafe/jev-preview"
    install_gateway(app).probe_decision_model = lambda selected: None
    create_bound(app, "decider", harness="jev", model=model, cwd=app.test_workspace)
    error = _refused(app, "agent.start", {"name": "decider", "harness": "jev",
        "modelConfiguration": {"harness": "jev", "mode": "headless", "model": model}})
    assert error.code == "INVALID_ARGUMENT" and "mobe agent model configure" in str(error)
    assert not launcher.launches
