"""B5b workflow state error vocabulary, ordering, visibility, and gate pins."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.domain.pac.graphs.authority.commands import (
    PacGraphOverloaded,
    PacGraphTimeout,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.identity import (
    PAC_PRINCIPAL_UNVERIFIED,
    WORKFLOW_WORKER_RECEIPT_MISMATCH,
    PacError,
)
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
)
from tests.daemon.onboarding.wire.wire_support import (
    OwnerlessHome,
    gateway_options,
)
from tests.support.golden.app import (
    ALPHA,
    BETA,
    OWNER_USER,
    GoldenDaemon,
    golden_daemon as golden_daemon,
)

from .support import (
    EXPECTED_ERRORS,
    STATE_METHODS,
    ProxyApp,
    caller_claims,
    params_for,
    single_node_workflow_yaml,
    sqlite_db,
    start_live_workflow,
    two_node_workflow_yaml,
    wire,
)

ERROR_PAYLOADS: dict[str, dict[str, Any]] = {
    PAC_PRINCIPAL_UNVERIFIED: {"cause": "STALE_SESSION"},
}


def _proxy_error(
    method: str, code: str, data: dict[str, Any] | None = None
) -> DaemonRequestError:
    app = ProxyApp(
        error=DaemonRequestError(code, "workflow state producer refusal", data)
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    return caught.value


@pytest.mark.parametrize("method", STATE_METHODS)
def test_expected_errors_are_declared_for_each_method(method: str) -> None:
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    declared = {error.code: error for error in binding.spec.errors}
    assert EXPECTED_ERRORS[method] <= set(declared)
    assert declared[PAC_PRINCIPAL_UNVERIFIED].data_schema is not None


@pytest.mark.parametrize("method", STATE_METHODS)
def test_declared_error_stubs_preserve_code_message_and_data(
    method: str,
) -> None:
    for code in sorted(EXPECTED_ERRORS[method]):
        data = ERROR_PAYLOADS.get(code)
        caught = _proxy_error(method, code, data)
        assert caught.code == code
        assert caught.data == data
        assert str(caught) == "workflow state producer refusal"


@pytest.mark.parametrize("method", STATE_METHODS)
@pytest.mark.parametrize(
    "cause", ["CALLER_NOT_AUTHORIZED", "STALE_SESSION", "SESSION_SUPERSEDED"]
)
def test_principal_unverified_cause_variants_survive(
    method: str, cause: str
) -> None:
    caught = _proxy_error(method, PAC_PRINCIPAL_UNVERIFIED, {"cause": cause})
    assert caught.code == PAC_PRINCIPAL_UNVERIFIED
    assert caught.data == {"cause": cause}


@pytest.mark.parametrize(
    ("method", "code", "data"),
    [
        (
            "workflow.status",
            PAC_PRINCIPAL_UNVERIFIED,
            {"cause": "secret-marker", "extra": True},
        ),
        ("workflow.status", PAC_PRINCIPAL_UNVERIFIED, {}),
        (
            "workflow.status",
            "WORKFLOW_NOT_FOUND",
            {"secret": "secret-marker"},
        ),
        (
            "workflow.node.inspect",
            "WORKFLOW_NODE_NOT_FOUND",
            {"secret": "secret-marker"},
        ),
        (
            "workflow.cancel",
            "WORKFLOW_NOT_OWNER",
            {"secret": "secret-marker"},
        ),
        (
            "workflow.history.status",
            "WORKFLOW_NOT_FOUND",
            {"secret": "secret-marker"},
        ),
        (
            "workflow.status",
            "UNDECLARED_WORKFLOW_CODE",
            {"secret": "secret-marker"},
        ),
        (
            "workflow.node.inspect",
            "UNDECLARED_WORKFLOW_CODE",
            None,
        ),
        (
            "workflow.cancel",
            "UNDECLARED_WORKFLOW_CODE",
            None,
        ),
        (
            "workflow.history.status",
            "UNDECLARED_WORKFLOW_CODE",
            None,
        ),
    ],
)
def test_undeclared_or_malformed_error_data_folds_without_marker_leak(
    method: str, code: str, data: dict[str, Any] | None
) -> None:
    caught = _proxy_error(method, code, data)
    assert caught.code == ipc_errors.DAEMON_ERROR
    assert "secret-marker" not in str(caught)


@pytest.mark.parametrize("method", STATE_METHODS)
@pytest.mark.parametrize(
    ("bad_caller", "expected_cause"),
    [
        ({}, ipc_errors.CALLER_NOT_AUTHORIZED),
        ({"actor": ALPHA}, ipc_errors.CALLER_NOT_AUTHORIZED),
        (
            {"actor": OWNER_USER, "sessionRef": "bogus-session"},
            ipc_errors.INVALID_ARGUMENT,
        ),
        (
            {"actor": ALPHA, "sessionRef": "wrong-session"},
            ipc_errors.CALLER_NOT_AUTHORIZED,
        ),
    ],
    ids=["empty", "missing-session", "owner-with-session", "wrong-session"],
)
def test_real_unauthenticated_caller_control_precedes_service_and_params(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
    bad_caller: dict[str, str],
    expected_cause: str,
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None
    with pytest.raises(DaemonRequestError) as caught:
        app._ipc_workflow_status_group(method, dict(bad_caller))
    assert caught.value.code == PAC_PRINCIPAL_UNVERIFIED
    assert caught.value.data == {"cause": expected_cause}


@pytest.mark.parametrize("method", STATE_METHODS)
def test_real_unauthenticated_caller_registered_precedes_service_and_params(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, {})
    assert caught.value.code == PAC_PRINCIPAL_UNVERIFIED
    assert caught.value.data == {"cause": ipc_errors.CALLER_NOT_AUTHORIZED}


@pytest.mark.parametrize(
    "method", ("workflow.status", "workflow.node.inspect", "workflow.cancel")
)
def test_real_unavailable_service_precedes_run_id_validation(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    assert app._workflow_service is None

    with pytest.raises(DaemonRequestError) as producer:
        app._ipc_workflow_status_group(method, {"actor": OWNER_USER})
    assert producer.value.code == ipc_errors.WORKFLOW_UNAVAILABLE
    assert producer.value.data is None

    with pytest.raises(DaemonRequestError) as registered:
        METHOD_REGISTRY.invoke(app, method, {"actor": OWNER_USER})
    assert registered.value.code == ipc_errors.WORKFLOW_UNAVAILABLE
    assert registered.value.data is None


@pytest.mark.parametrize("method", STATE_METHODS)
@pytest.mark.parametrize("bad_run_id", [None, "", 123, []])
def test_real_handler_owned_run_id_validation_rejects_bad_values(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
    bad_run_id: Any,
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    params: dict[str, Any] = {"actor": OWNER_USER}
    if bad_run_id is not None:
        params["runId"] = bad_run_id

    with pytest.raises(DaemonRequestError) as producer:
        app._ipc_workflow_status_group(method, dict(params))
    assert producer.value.code == ipc_errors.INVALID_ARGUMENT

    with pytest.raises(DaemonRequestError) as registered:
        METHOD_REGISTRY.invoke(app, method, params)
    assert registered.value.code == ipc_errors.INVALID_ARGUMENT


@pytest.mark.parametrize(
    ("method", "expected_code"),
    [
        ("workflow.status", "WORKFLOW_NOT_FOUND"),
        ("workflow.node.inspect", "WORKFLOW_NOT_FOUND"),
        ("workflow.cancel", "WORKFLOW_NOT_OWNER"),
        ("workflow.history.status", "WORKFLOW_NOT_FOUND"),
    ],
)
def test_real_whitespace_run_id_reaches_lookup_not_param_rejection(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
    expected_code: str,
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    params = {"actor": OWNER_USER, "runId": "   "}

    with pytest.raises(DaemonRequestError) as producer:
        app._ipc_workflow_status_group(method, dict(params))
    assert producer.value.code == expected_code

    with pytest.raises(DaemonRequestError) as registered:
        METHOD_REGISTRY.invoke(app, method, params)
    assert registered.value.code == expected_code


@pytest.mark.parametrize("method", STATE_METHODS)
def test_non_object_params_refused_on_wire_control_and_registry(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
) -> None:
    daemon = golden_daemon()
    response = wire(daemon.app, method, [])
    assert response["error"]["code"] == ipc_errors.INVALID_ARGUMENT
    assert response["error"]["message"] == "params must be an object"

    with pytest.raises(DaemonRequestError) as registered:
        METHOD_REGISTRY.invoke(ProxyApp(), method, [])
    assert registered.value.code == ipc_errors.INVALID_ARGUMENT


def test_real_status_lookup_and_visibility_ordering_control_and_registered(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="status-vis"),
        operation_key="status-visibility",
    )

    for caller in ({"actor": OWNER_USER}, caller_claims("gamma")):
        missing_params = {**caller, "runId": "workflow-missing"}
        with pytest.raises(DaemonRequestError) as producer:
            app._ipc_workflow_status_group(
                "workflow.status", dict(missing_params)
            )
        assert producer.value.code == "WORKFLOW_NOT_FOUND"
        with pytest.raises(DaemonRequestError) as registered:
            METHOD_REGISTRY.invoke(app, "workflow.status", missing_params)
        assert registered.value.code == "WORKFLOW_NOT_FOUND"

    non_participant = {**caller_claims("gamma"), "runId": run_id}
    with pytest.raises(DaemonRequestError) as producer_denied:
        app._ipc_workflow_status_group(
            "workflow.status", dict(non_participant)
        )
    assert producer_denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert (
        str(producer_denied.value) == "caller is not a participant of this graph"
    )
    with pytest.raises(DaemonRequestError) as registered_denied:
        METHOD_REGISTRY.invoke(app, "workflow.status", non_participant)
    assert registered_denied.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert (
        str(registered_denied.value)
        == "caller is not a participant of this graph"
    )


def test_real_cancel_ownership_and_lookup_ordering_control_and_registered(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    workflow = daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="cancel-order"),
        operation_key="cancel-ownership-order",
    )
    bound_run_id = workflow.start(
        yaml_text=single_node_workflow_yaml(BETA, name="cancel-bound-only"),
        sender=BOUND_TARGET,
        operation_key="cancel-bound-only",
    )["runId"]

    refusal_cases = [
        {"actor": OWNER_USER, "runId": "workflow-missing"},
        {**caller_claims("gamma"), "runId": "workflow-missing"},
        {**caller_claims("beta"), "runId": run_id},
        {**caller_claims("gamma"), "runId": run_id},
        {"actor": OWNER_USER, "runId": bound_run_id},
    ]
    for params in refusal_cases:
        with pytest.raises(DaemonRequestError) as producer:
            app._ipc_workflow_status_group("workflow.cancel", dict(params))
        assert producer.value.code == "WORKFLOW_NOT_OWNER"
        assert str(producer.value) == "only the graph creator can cancel"

        with pytest.raises(DaemonRequestError) as registered:
            METHOD_REGISTRY.invoke(app, "workflow.cancel", params)
        assert registered.value.code == "WORKFLOW_NOT_OWNER"
        assert str(registered.value) == "only the graph creator can cancel"

    assert workflow.status(run_id=run_id)["state"] == "running"
    assert workflow.status(run_id=bound_run_id)["state"] == "running"


def test_real_inspect_lookup_visibility_and_target_ordering_control_and_registered(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=two_node_workflow_yaml(ALPHA, BETA, name="inspect-order"),
        starter=caller_claims("alpha"),
        operation_key="inspect-ordering",
    )

    missing_graph = {"actor": OWNER_USER, "runId": "workflow-missing"}
    with pytest.raises(DaemonRequestError) as producer_missing:
        app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(missing_graph)
        )
    assert producer_missing.value.code == "WORKFLOW_NOT_FOUND"
    with pytest.raises(DaemonRequestError) as registered_missing:
        METHOD_REGISTRY.invoke(app, "workflow.node.inspect", missing_graph)
    assert registered_missing.value.code == "WORKFLOW_NOT_FOUND"

    non_participant_no_target = {**caller_claims("gamma"), "runId": run_id}
    with pytest.raises(DaemonRequestError) as producer_non_part:
        app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(non_participant_no_target)
        )
    assert producer_non_part.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert (
        str(producer_non_part.value)
        == "caller is not a participant of this graph"
    )
    with pytest.raises(DaemonRequestError) as registered_non_part:
        METHOD_REGISTRY.invoke(
            app, "workflow.node.inspect", non_participant_no_target
        )
    assert registered_non_part.value.code == ipc_errors.CALLER_NOT_AUTHORIZED

    for bad_target in (None, "", 7):
        params: dict[str, Any] = {"actor": OWNER_USER, "runId": run_id}
        if bad_target is not None:
            params["target"] = bad_target
        with pytest.raises(DaemonRequestError) as producer_target:
            app._ipc_workflow_status_group(
                "workflow.node.inspect", dict(params)
            )
        assert producer_target.value.code == ipc_errors.INVALID_ARGUMENT
        with pytest.raises(DaemonRequestError) as registered_target:
            METHOD_REGISTRY.invoke(app, "workflow.node.inspect", params)
        assert registered_target.value.code == ipc_errors.INVALID_ARGUMENT

    for missing_target in ("absent", "   "):
        missing_node = {
            "actor": OWNER_USER,
            "runId": run_id,
            "target": missing_target,
        }
        with pytest.raises(DaemonRequestError) as producer_node:
            app._ipc_workflow_status_group(
                "workflow.node.inspect", dict(missing_node)
            )
        assert producer_node.value.code == "WORKFLOW_NODE_NOT_FOUND"
        assert str(producer_node.value) == missing_target
        with pytest.raises(DaemonRequestError) as registered_node:
            METHOD_REGISTRY.invoke(app, "workflow.node.inspect", missing_node)
        assert registered_node.value.code == "WORKFLOW_NODE_NOT_FOUND"
        assert str(registered_node.value) == missing_target

    other_node_owner = {
        **caller_claims("beta"),
        "runId": run_id,
        "target": "step-a",
    }
    with pytest.raises(DaemonRequestError) as producer_other:
        app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(other_node_owner)
        )
    assert producer_other.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert (
        str(producer_other.value)
        == "only the creator or node owner may read execution progress"
    )
    with pytest.raises(DaemonRequestError) as registered_other:
        METHOD_REGISTRY.invoke(app, "workflow.node.inspect", other_node_owner)
    assert registered_other.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert (
        str(registered_other.value)
        == "only the creator or node owner may read execution progress"
    )


def test_real_roster_mismatch_propagates_through_status_inspect_and_cancel(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    workflow = daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="corrupt-roster"),
        operation_key="corrupt-roster-run",
    )
    with sqlite_db(workflow.database) as db:
        db.execute(
            "UPDATE workflow_graphs SET roster_digest='0' WHERE graph_id=?",
            (run_id,),
        )

    for method, extra in (
        ("workflow.status", {}),
        ("workflow.node.inspect", {"target": "work"}),
        ("workflow.cancel", {}),
    ):
        params = {"actor": OWNER_USER, "runId": run_id, **extra}
        with pytest.raises(DaemonRequestError) as producer:
            app._ipc_workflow_status_group(method, dict(params))
        assert producer.value.code == WORKFLOW_WORKER_RECEIPT_MISMATCH

        with pytest.raises(DaemonRequestError) as registered:
            METHOD_REGISTRY.invoke(app, method, params)
        assert registered.value.code == WORKFLOW_WORKER_RECEIPT_MISMATCH


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (PacGraphOverloaded("overloaded"), "PAC_GRAPH_OVERLOADED"),
        (PacGraphTimeout("cancel-1"), "PAC_GRAPH_PENDING"),
    ],
    ids=["overloaded", "pending"],
)
def test_real_cancel_authority_backpressure_errors_survive_registration(
    golden_daemon: Callable[..., GoldenDaemon],
    monkeypatch: pytest.MonkeyPatch,
    failure: PacError,
    expected_code: str,
) -> None:
    daemon = golden_daemon()
    workflow = daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="cancel-authority"),
        operation_key=f"cancel-authority-{expected_code}",
    )
    monkeypatch.setattr(
        workflow,
        "_graph_authority",
        SimpleNamespace(
            cancel_workflow=lambda **_kwargs: (_ for _ in ()).throw(failure)
        ),
    )

    params = {"actor": OWNER_USER, "runId": run_id}
    with pytest.raises(DaemonRequestError) as producer:
        app._ipc_workflow_status_group("workflow.cancel", dict(params))
    assert producer.value.code == expected_code

    with pytest.raises(DaemonRequestError) as registered:
        METHOD_REGISTRY.invoke(app, "workflow.cancel", params)
    assert registered.value.code == expected_code


def test_real_remote_inspect_non_unavailable_error_propagates(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    app._remote_workflow = SimpleNamespace(
        forward=lambda *_args: (_ for _ in ()).throw(
            PacError("WORKFLOW_REMOTE_INVALID", "corrupt remote grant")
        ),
        close=lambda: None,
    )
    params = {"actor": OWNER_USER, "runId": "wf-remote", "target": "work"}
    try:
        with pytest.raises(DaemonRequestError) as producer:
            app._ipc_workflow_status_group(
                "workflow.node.inspect", dict(params)
            )
        assert producer.value.code == "WORKFLOW_REMOTE_INVALID"

        with pytest.raises(DaemonRequestError) as registered:
            METHOD_REGISTRY.invoke(app, "workflow.node.inspect", params)
        assert registered.value.code == "WORKFLOW_REMOTE_INVALID"
    finally:
        app._remote_workflow = None


@pytest.mark.parametrize("method", STATE_METHODS)
def test_restore_gate_precedes_every_workflow_state_method_control(
    golden_daemon: Callable[..., GoldenDaemon],
    method: str,
) -> None:
    daemon = golden_daemon()
    app = daemon.app
    app._restore_done.clear()
    try:
        with pytest.raises(DaemonRequestError) as caught:
            app.handle(method, params_for(method))
    finally:
        app._restore_done.set()
    assert caught.value.code == ipc_errors.DAEMON_RESTORING


class BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_bootstrap_admission_and_unknown_workflow_names_control(
    golden_daemon: Callable[..., GoldenDaemon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon = golden_daemon()
    for unknown in (
        "workflow.bogus",
        "workflow.history.bogus",
        "workflow.history.otherlist",
    ):
        with pytest.raises(DaemonRequestError) as serving:
            daemon.app.handle(unknown, {"actor": OWNER_USER})
        assert serving.value.code == ipc_errors.METHOD_NOT_FOUND
        assert serving.value.data is None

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
        for method in STATE_METHODS:
            with pytest.raises(DaemonRequestError) as caught:
                admitted.call(method, {})
            assert caught.value.code == ACCOUNT_REQUIRED
            assert caught.value.data == {
                "reason": ACCOUNT_REQUIRED,
                "phase": "bootstrap",
                "method": method,
            }
        for unknown in ("workflow.bogus", "workflow.history.bogus"):
            with pytest.raises(DaemonRequestError) as caught:
                admitted.call(unknown, {"actor": OWNER_USER})
            assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
            assert caught.value.data is None
    finally:
        admitted.close()
        home.cleanup()
