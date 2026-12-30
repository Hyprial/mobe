"""B4 routine control errors, payloads, admission gates and failure folding."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import PAC_PRINCIPAL_UNVERIFIED as PAC_PRINCIPAL_UNVERIFIED
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    _scheduled_routine,
    address,
    application,
    enable_routines,
)

from .support import (
    CONTROL_METHODS,
    EXPECTED_ERRORS,
    ProxyApp,
    caller_error,
    params_for,
)

ERROR_PAYLOADS = {
    ipc_errors.MODEL_OPERATION_CAPACITY_EXCEEDED: {
        "phase": "bind",
        "reason": "operation-capacity",
    },
    PAC_PRINCIPAL_UNVERIFIED: {"cause": "STALE_SESSION"},
    ipc_errors.DISPATCH_ROLE_MISMATCH: {
        "target": "agent:op:node-1:mobe-user",
        "role": "execute",
    },
    ipc_errors.SENDER_UNRESOLVED: {"sender": "ghost"},
    ipc_errors.AMBIGUOUS_TARGET: {
        "alias": "worker",
        "kind": "agent",
        "candidates": ["a.one", "a.two"],
    },
    ipc_errors.AGENT_ADDRESS_RETIRED: {
        "target": "agent:op:node-1:foo",
        "address": "agent:op:node-1:a.abcdefghijklmnopqrstuvwxyz",
        "agentId": "a.abcdefghijklmnopqrstuvwxyz",
    },
    "ROUTINE_LAST_BINDING": {
        "routine": "duty",
        "actor": "agent:op:node-1:foo",
    },
}


def _app(tmp_path: Path):
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    app.agents.create("foo")
    return app


def _proxy_error(
    method: str, code: str, data: dict[str, Any] | None = None
) -> DaemonRequestError:
    app = ProxyApp(error=DaemonRequestError(code, "routine producer refusal", data))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    return caught.value


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_known_routine_errors_are_declared_for_their_methods(method: str) -> None:
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    declared = {error.code for error in binding.spec.errors}
    assert EXPECTED_ERRORS[method] <= declared
    assert "ROUTINE_QUARANTINED" not in declared
    assert "ROUTINE_REGISTRATION_INVALID" not in declared
    if method == "routine.remove":
        assert (
            not {
                "ROUTINE_COORDINATOR_IDENTITY_MISMATCH",
                "ROUTINE_COORDINATOR_UNAVAILABLE",
            }
            & declared
        )
    if method != "routine.set":
        return
    assert (
        not {
            "ROUTINE_COORDINATOR_CONFLICT",
            "ROUTINE_COORDINATOR_INVALID",
            "ROUTINE_COORDINATOR_IDENTITY_MISMATCH",
            "ROUTINE_COORDINATOR_UNAVAILABLE",
            "ROUTINE_OPERATION_CONFLICT",
            "ROUTINE_COORDINATOR_BUSY",
            "ROUTINE_COORDINATOR_FAILED",
            "ROUTINE_LAST_BINDING",
        }
        & declared
    )


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_declared_routine_error_stubs_preserve_code_and_data(method: str) -> None:
    for code in sorted(EXPECTED_ERRORS[method]):
        caught = _proxy_error(method, code, ERROR_PAYLOADS.get(code))
        assert caught.code == code
        assert caught.data == ERROR_PAYLOADS.get(code)
        assert str(caught) == "routine producer refusal"


@pytest.mark.parametrize("method", ["routine.add", "routine.set"])
@pytest.mark.parametrize(
    ("code", "data"),
    [
        (PAC_PRINCIPAL_UNVERIFIED, {"cause": "SESSION_SUPERSEDED"}),
        (
            ipc_errors.DISPATCH_ROLE_MISMATCH,
            {"target": "agent:op:node-1:foo", "role": "execute"},
        ),
        (ipc_errors.SENDER_UNRESOLVED, {"sender": "ghost"}),
        (
            ipc_errors.AMBIGUOUS_TARGET,
            {"alias": "foo", "kind": "agent"},
        ),
        (
            ipc_errors.AMBIGUOUS_TARGET,
            {"alias": "foo", "kind": "agent", "candidates": ["a.one", "a.two"]},
        ),
        (ipc_errors.TARGET_UNRESOLVED, {"alias": "foo", "kind": "agent"}),
        (
            ipc_errors.AMBIGUOUS_TARGET,
            {
                "target": "foo",
                "candidates": ["agent:op:node-1:a.one", "agent:op:node-1:a.two"],
            },
        ),
        (
            ipc_errors.TARGET_UNRESOLVED,
            {"alias": "foo", "kind": "agent", "candidates": ["a.one"]},
        ),
        (ipc_errors.TARGET_UNRESOLVED, {"target": "agent:op:node-1:missing"}),
        (
            ipc_errors.AGENT_ADDRESS_RETIRED,
            {
                "target": "agent:op:node-1:foo",
                "address": "agent:op:node-1:a.abcdefghijklmnopqrstuvwxyz",
                "agentId": "a.abcdefghijklmnopqrstuvwxyz",
            },
        ),
        (ipc_errors.INVALID_ARGUMENT, {"sender": "agent:bad"}),
    ],
)
def test_admission_error_data_shapes_survive(
    method: str, code: str, data: dict[str, Any]
) -> None:
    caught = _proxy_error(method, code, data)
    assert (caught.code, caught.data) == (code, data)


@pytest.mark.parametrize("method", CONTROL_METHODS)
@pytest.mark.parametrize(
    "cause", ["STALE_SESSION", "SESSION_SUPERSEDED", "CALLER_NOT_AUTHORIZED"]
)
def test_declaration_preserves_the_cause_from_a_caller_error_stub(
    method: str, cause: str
) -> None:
    app = ProxyApp(caller_error=caller_error(cause))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == PAC_PRINCIPAL_UNVERIFIED
    assert caught.value.data == {"cause": cause}
    assert app.calls == []


def test_remove_last_binding_error_data_survives() -> None:
    data = ERROR_PAYLOADS["ROUTINE_LAST_BINDING"]
    caught = _proxy_error("routine.remove", "ROUTINE_LAST_BINDING", data)
    assert (caught.code, caught.data) == ("ROUTINE_LAST_BINDING", data)


@pytest.mark.parametrize(
    ("method", "code", "data"),
    [
        (
            "routine.add",
            PAC_PRINCIPAL_UNVERIFIED,
            {"cause": "secret-marker", "extra": True},
        ),
        (
            "routine.add",
            ipc_errors.DISPATCH_ROLE_MISMATCH,
            {"target": "secret-marker"},
        ),
        (
            "routine.set",
            ipc_errors.TARGET_UNRESOLVED,
            {"target": "secret-marker", "extra": True},
        ),
        (
            "routine.set",
            ipc_errors.AGENT_ADDRESS_RETIRED,
            {"address": "secret-marker"},
        ),
        (
            "routine.remove",
            "ROUTINE_LAST_BINDING",
            {"routine": "secret-marker"},
        ),
        ("routine.add", "ROUTINE_NOT_FOUND", {"secret": "secret-marker"}),
    ],
)
def test_malformed_or_undeclared_error_data_folds_without_marker_leak(
    method: str, code: str, data: dict[str, Any]
) -> None:
    caught = _proxy_error(method, code, data)
    assert caught.code == ipc_errors.DAEMON_ERROR
    assert "secret-marker" not in str(caught)


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_real_unavailable_service_error_is_preserved(
    tmp_path: Path, method: str
) -> None:
    app = application(tmp_path)
    app._routine_service.close()
    app._routine_service = None
    params = params_for(method)
    params["actor"] = "user:op"
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params)
    assert caught.value.code == ipc_errors.ROUTINE_UNAVAILABLE
    assert caught.value.data is None


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_real_unauthenticated_caller_precedes_unavailable_service(
    tmp_path: Path, method: str
) -> None:
    app = application(tmp_path)
    app._routine_service.close()
    app._routine_service = None
    params = params_for(method)
    del params["actor"]
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params)
    assert caught.value.code == PAC_PRINCIPAL_UNVERIFIED
    assert caught.value.data == {"cause": "CALLER_NOT_AUTHORIZED"}


def test_real_add_schema_error_and_set_immutable_errors(tmp_path: Path) -> None:
    app = _app(tmp_path)
    actor = address(app, "foo")
    with pytest.raises(DaemonRequestError) as malformed:
        METHOD_REGISTRY.invoke(
            app, "routine.add", {"yaml": "version: 2\nname: [", "actor": "user:op"}
        )
    assert malformed.value.code == ipc_errors.ROUTINE_SCHEMA_ERROR

    METHOD_REGISTRY.invoke(
        app,
        "routine.add",
        {"yaml": _scheduled_routine("duty", actor), "actor": "user:op"},
    )
    with pytest.raises(DaemonRequestError) as renamed:
        METHOD_REGISTRY.invoke(
            app,
            "routine.set",
            {
                "name": "duty",
                "yaml": _scheduled_routine("renamed", actor),
                "actor": "user:op",
            },
        )
    assert renamed.value.code == ipc_errors.ROUTINE_NAME_IMMUTABLE

    app.agents.create("bar")
    with pytest.raises(DaemonRequestError) as rebound:
        METHOD_REGISTRY.invoke(
            app,
            "routine.set",
            {
                "name": "duty",
                "yaml": _scheduled_routine("duty", address(app, "bar")),
                "actor": "user:op",
            },
        )
    assert rebound.value.code == ipc_errors.ROUTINE_BINDING_IMMUTABLE
    assert app._routine_service.export(name="duty")["name"] == "duty"


def test_real_set_ownership_refusal_precedes_yaml_parsing_and_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    actor = address(app, "foo")
    original = _scheduled_routine("duty", actor)
    METHOD_REGISTRY.invoke(app, "routine.add", {"yaml": original, "actor": "user:op"})
    monkeypatch.setattr(
        app, "workflow_caller", lambda _params: "agent:op:node-1:foreign"
    )
    monkeypatch.setattr(app, "routine_caller_is", lambda *_args: False)

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "routine.set",
            {"name": "duty", "yaml": "not: [valid", "actor": "foreign"},
        )

    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert str(caught.value) == "caller does not own this routine"
    assert app._routine_service.export(name="duty")["yaml"] == original


def test_real_add_has_no_remove_set_ownership_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    monkeypatch.setattr(
        app, "workflow_caller", lambda _params: "agent:op:node-1:foreign"
    )
    monkeypatch.setattr(
        app,
        "routine_caller_is",
        lambda *_args: (_ for _ in ()).throw(AssertionError("add ownership gate used")),
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "routine.add", {"yaml": "not: [valid", "actor": "foreign"}
        )
    assert caught.value.code == ipc_errors.ROUTINE_SCHEMA_ERROR


@pytest.mark.parametrize("method", CONTROL_METHODS)
def test_restore_gate_still_precedes_every_routine_control_handler(
    tmp_path: Path, method: str
) -> None:
    app = application(tmp_path)
    app._restore_done.clear()
    try:
        with pytest.raises(DaemonRequestError) as caught:
            app.handle(method, params_for(method))
    finally:
        app._restore_done.set()
    assert caught.value.code == ipc_errors.DAEMON_RESTORING


@pytest.mark.parametrize(
    "params", [{}, {"actor": "user:op"}], ids=["caller-free", "owner"]
)
def test_unknown_routine_is_refused_by_serving_dispatch(
    tmp_path: Path, params: dict[str, str]
) -> None:
    app = application(tmp_path)
    with pytest.raises(DaemonRequestError) as caught:
        app.handle("routine.bogus", params)
    assert (caught.value.code, str(caught.value), caught.value.data) == (
        ipc_errors.METHOD_NOT_FOUND,
        "unknown daemon method routine.bogus",
        None,
    )


class BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_bootstrap_admission_and_unknown_routine_names_stay_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = OwnerlessHome()
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(home.home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home.state))
    admitted = BootstrapDispatcher.admit(
        app=BootstrapApp(),
        home=home.home,
        state_dir=home.state,
        socket_path=home.socket,
        policy=WIRE_POLICY,
        gateway_options=gateway_options(),
    )
    try:
        for method in CONTROL_METHODS:
            with pytest.raises(DaemonRequestError) as caught:
                admitted.call(method, {})
            assert caught.value.code == ACCOUNT_REQUIRED
            assert caught.value.data == {
                "reason": ACCOUNT_REQUIRED,
                "phase": "bootstrap",
                "method": method,
            }
        for params in ({}, {"actor": "user:op"}):
            with pytest.raises(DaemonRequestError) as unknown:
                admitted.call("routine.bogus", params)
            assert unknown.value.code == ipc_errors.METHOD_NOT_FOUND
            assert unknown.value.data is None
    finally:
        admitted.close()
        home.cleanup()
