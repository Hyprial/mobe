"""The operator confirms a host over local IPC. No other caller may run those writes."""

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.harnesses.external.link.test_wire import wait_for
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)
from ..rig import external, supervised as supervised
from ..support import confirmation, operator as operator, proposal


def invoke(rig, method, params, origin="ipc"):
    return METHOD_REGISTRY.invoke(rig.app, method, params, trusted_message_origin=origin)


def offer():
    return {"name": "foo", "operation": "begin", "host": proposal()}


@pytest.mark.parametrize("origin", [None, "local-gui", "local-operator", "member-relay", "bound-agent"])
def test_only_ipc_can_manage_the_program(supervised, origin):
    rig = supervised
    launch = external(rig)
    for method, params in [
        ("agent.connector.prepare", offer()),
        ("agent.connector.status", {"name": "foo"}),
        ("agent.connector.release", {"name": "foo", "operation": "bye", "version": "a" * 32}),
        ("agent.start", launch),
        ("agent.start", {"name": "foo", "mode": "interactive", "harness": "external"}),
        ("agent.start", {"name": "foo", "harness": "pi", "mode": "interactive", "model": "pool/model",
                         "connector": {"replace": True, "version": "a" * 32,
                                       "bindingRevision": 2, "operation": "take-back"}}),
    ]:
        with pytest.raises(DaemonRequestError) as exc:
            invoke(rig, method, params, origin)
        assert exc.value.code == "LOCAL_OPERATOR_REQUIRED", method
    assert not rig.app.agents.get("foo")


def test_approve_query_and_release_over_ipc(supervised):
    rig = supervised
    prepared = invoke(rig, "agent.connector.prepare", offer())
    assert prepared["member"] == "foo" and prepared["create"] and prepared["account"] == "test-user"
    assert not rig.app.agents.get("foo")
    for name in ("prepare", "status", "release"):
        spec = METHOD_REGISTRY.get(f"agent.connector.{name}").spec
        assert spec.audience == ("local-operator",) and not spec.http_exposed
    signed = confirmation(rig, prepared)
    result = invoke(rig, "agent.start", {"name": "foo", "harness": "external",
                                        "mode": "interactive", "connector": signed})
    assert result["accepted"] and "sessionRef" not in result
    def status():
        return invoke(rig, "agent.connector.status", {"name": "foo"})
    wait_for(lambda: status().get("endpoint"))
    assert status()["state"] == "offline"
    assert status()["version"] == prepared["version"]
    assert invoke(rig, "agent.stop", {"name": "foo"})["ok"]
    assert status()["state"] == "stopped"
    op = {"name": "foo", "version": prepared["version"], "operation": "release"}
    assert invoke(rig, "agent.connector.release", op)["state"] == "revoked"
    assert status()["state"] == "revoked" and "endpoint" not in status()
    assert invoke(rig, "agent.connector.release", op) == status()


@pytest.mark.parametrize("extra", [{"from": "other"}, {"publicKey": "caller"}, {"token": "unused"}])
def test_unexpected_properties_are_never_trusted(operator, extra):
    params = offer()
    params["host"].update(extra)
    with pytest.raises(DaemonRequestError) as exc:
        invoke(operator, "agent.connector.prepare", params)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert not operator.app.agents.get("foo")


def test_unapproved_installation_cannot_enrol_itself(operator):
    params = offer()
    params["host"]["host"] = "another-installation"
    with pytest.raises(DaemonRequestError) as exc:
        invoke(operator, "agent.connector.prepare", params)
    assert exc.value.code == "CALLER_NOT_AUTHORIZED"
    assert not operator.app.agents.get("foo")


@pytest.mark.parametrize("action", ["prepare", "release"])
@pytest.mark.parametrize(("case", "code"), [
    ("long-path", "TERMINAL_SOCKET_PATH_TOO_LONG"),
    ("unavailable", "TERMINAL_HOST_UNAVAILABLE"),
    ("unsupported", "MODEL_COMBINATION_UNSUPPORTED"),
    ("deleting", "AGENT_EXISTS"),
])
def test_preflight_error_survives_the_registry(operator, monkeypatch, action, case, code):
    from mobe.core.app.application.model_binding import admission
    from mobe.core.app.terminals.supervisor import environment

    rig = operator
    params = offer()
    if action == "release":
        rig.app.agents.create("foo", cwd=rig.app.test_workspace)
        params = {"name": "foo", "operation": "release", "version": "a" * 32}
    if case == "long-path":
        monkeypatch.setattr(environment, "local_ipc_path_limit", lambda: 1)
    elif case == "unavailable":
        def fail_limit():
            raise OSError("unavailable")

        monkeypatch.setattr(environment, "local_ipc_path_limit", fail_limit)
    elif case == "unsupported":
        monkeypatch.setattr(admission, "terminal_agents_supported", lambda: False)
    else:
        monkeypatch.setattr(rig.app.agents, "find_destroy_plan", lambda name: object() if name == "foo" else None)

    with pytest.raises(DaemonRequestError) as exc:
        invoke(rig, "agent.connector." + action, params)
    assert exc.value.code == code
    if case == "unsupported":
        assert exc.value.data == {"phase": "admission", "reason": "mode"}
    assert (rig.app.agents.get("foo") is None) == (action == "prepare")
    assert not rig.supervisor.rows
