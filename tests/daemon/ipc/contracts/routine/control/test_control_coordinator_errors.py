"""Isolated lifecycle and graph failures through the routine coordinator journal."""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.endpoints import (
    compose_daemon_worker_launch,
)
from mobe.core.app.daemon_wiring.routine_coordinator import RoutineCoordinatorAdapter
from mobe.core.app.daemon_wiring.routine_service import RoutineServiceAdapter
from mobe.core.app.lifecycle.lifecycle_coordinator import (
    LifecycleReservationOutcomeUnknown,
)
from mobe.core.app.lifecycle_manager.vocabulary import LifecycleResult, LifecycleState
from mobe.core.domain.pac.graphs.authority import PacGraphAuthority
from mobe.core.domain.pac.graphs.edits import create_graph
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.error.pac import PAC_GRAPH_NOT_OWNER
from mobe.kernel import AdmissionResult, DaemonRequestError, PortAdmission, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.application.actors.model_configuration.test_gateway import Provider
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    _scheduled_routine,
    address,
    application,
    enable_routine_coordinator,
    enable_routines,
)
from tests.support.members.model_binding import MODEL, configure_cells, save_agent_model

from .support import ProxyApp, params_for


def _owned_application(tmp_path, monkeypatch, *, harness="codex"):
    app = application(tmp_path)
    configure_cells(app, monkeypatch)
    save_agent_model(app, "duty-worker", harness)
    return app


def _owned_yaml(app, *, harness: str = "codex", model: str = MODEL) -> str:
    return (
        _scheduled_routine("duty", address(app, "duty-worker")).replace(
            "actor:", "produces:", 1
        )
        + f"launch: {{harness: {harness}, model: {model}}}\n"
    )


def _use_lifecycle_callbacks(app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    enable_routine_coordinator(app, tmp_path)
    port = app._routine_coordinator
    assert isinstance(port, RoutineCoordinatorAdapter)
    coordinator = port.coordinator
    monkeypatch.setattr(
        coordinator, "ensure_coordinator", app._ensure_added_routine_coordinator
    )
    monkeypatch.setattr(
        coordinator, "retire_coordinator", app._retire_routine_coordinator
    )
    return coordinator


def _failure(app, method: str, params: dict[str, str]) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as caught:
        app.handle(method, params)
    return caught.value


@pytest.mark.parametrize("method", ["routine.add", "routine.remove"])
@pytest.mark.parametrize("durable", [False, True], ids=["direct", "coordinator"])
def test_real_lifecycle_manager_unavailable_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, durable: bool
) -> None:
    app = _owned_application(tmp_path, monkeypatch)
    coordinator = (
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch) if durable else None
    )
    add_params = {
        "yaml": _owned_yaml(app),
        "actor": "user:op",
        "operationId": "create-duty",
    }
    params = add_params
    if method == "routine.remove":
        added = app.handle("routine.add", add_params)
        assert added["coordinator"]["actor"] == address(app, "duty-worker")
        params = {"name": "duty", "actor": "user:op", "operationId": "remove-duty"}

    with monkeypatch.context() as unavailable:
        unavailable.setattr(app, "_lifecycle_manager", None)
        failures = [_failure(app, method, params)]
    if coordinator is not None:
        projection = coordinator.projection(params["operationId"])
        assert projection.error_code == ipc_errors.LIFECYCLE_MANAGER_UNAVAILABLE
        assert coordinator.close()
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch)
        failures.append(_failure(app, method, params))

    assert [(error.code, str(error), error.data) for error in failures] == [
        (
            ipc_errors.LIFECYCLE_MANAGER_UNAVAILABLE,
            "lifecycle manager is not running",
            None,
        )
    ] * len(failures)


@pytest.mark.parametrize("method", ["routine.add", "routine.remove"])
@pytest.mark.parametrize("durable", [False, True], ids=["direct", "coordinator"])
def test_reservation_unknown_keeps_only_the_produced_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, durable: bool
) -> None:
    app = _owned_application(tmp_path, monkeypatch)
    coordinator = (
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch) if durable else None
    )
    params = {"yaml": _owned_yaml(app), "actor": "user:op", "operationId": "add-duty"}
    if method == "routine.remove":
        app.handle("routine.add", params)
        params = {"name": "duty", "actor": "user:op", "operationId": "remove-duty"}
    operations = []

    def submit(operation):
        operations.append(operation.operation_id)
        raise LifecycleReservationOutcomeUnknown(operation.operation_id)

    monkeypatch.setattr(app._lifecycle_manager, "submit", submit)
    if method == "routine.add":
        monkeypatch.setattr(
            app, "_harness_last_error", lambda _spec: "published launch refusal"
        )
    caught = _failure(app, method, params)
    (operation_id,) = operations
    data = {"operationId": operation_id}
    if method == "routine.add":
        data["lastError"] = "published launch refusal"
    expected = (
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        f"lifecycle reservation outcome is unknown: {operation_id}",
        data,
    )
    assert (caught.code, str(caught), caught.data) == expected
    if coordinator is not None:
        assert coordinator.close()
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch)
        replay = _failure(app, method, params)
        assert (replay.code, str(replay), replay.data) == expected
        assert operations == [operation_id]


@pytest.mark.parametrize(
    ("mode", "code", "data"),
    [
        ("refused", ipc_errors.DAEMON_START_FAILED, None),
        ("unsettled", ipc_errors.LIFECYCLE_OPERATION_UNSETTLED, None),
        (
            "receipt",
            ipc_errors.HARNESS_START_FAILED,
            {"lastError": "published launch refusal"},
        ),
        (
            "receipt",
            ipc_errors.SERVICE_UNAVAILABLE,
            {"lastError": "published launch refusal"},
        ),
        (
            "receipt",
            ipc_errors.TARGET_NOT_FOUND,
            {"lastError": "published launch refusal"},
        ),
        (
            "model-receipt",
            ipc_errors.MODEL_AUTH_UNAVAILABLE,
            {"phase": "authorize", "reason": "unreadable"},
        ),
        (
            "model-admission",
            ipc_errors.MODEL_CONFIGURATION_INCOMPLETE,
            {"phase": "bind", "reason": "state-unreadable"},
        ),
    ],
)
@pytest.mark.parametrize("durable", [False, True], ids=["direct", "coordinator"])
def test_routine_add_preserves_real_launch_failure_translation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    code: str,
    data: dict[str, str] | None,
    durable: bool,
) -> None:
    harness = "pi" if mode == "model-receipt" else "codex"
    app = _owned_application(tmp_path, monkeypatch, harness=harness)
    if durable:
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch)

    def submit(_operation):
        assert mode != "model-admission"
        return PortAdmission.CLOSING if mode == "refused" else PortAdmission.ACCEPTED

    def wait(operation_id, _timeout):
        if mode == "unsettled":
            raise TimeoutError()
        detail = "harness refused launch"
        if mode == "model-receipt":
            detail = f"harness.ensure failed: {code}: {code}: authorize/unreadable"
        return LifecycleResult(
            operation_id, LifecycleState.FAILED, (), (), detail, code
        )

    def unreadable(*_args):
        raise OSError("isolated binding store unavailable")

    monkeypatch.setattr(app._lifecycle_manager, "submit", submit)
    monkeypatch.setattr(app._lifecycle_manager, "wait", wait)
    if mode == "receipt":
        monkeypatch.setattr(
            app, "_harness_last_error", lambda _spec: "published launch refusal"
        )
    if mode == "model-admission":
        monkeypatch.setattr(
            type(app.desired_state.model_binding_store), "status", unreadable
        )
    caught = _failure(
        app,
        "routine.add",
        {"yaml": _owned_yaml(app, harness=harness), "actor": "user:op"},
    )
    assert (caught.code, caught.data) == (code, data)


@pytest.mark.parametrize(
    ("models", "code", "data"),
    [
        (
            None,
            ipc_errors.SERVICE_UNAVAILABLE,
            {
                "phase": "admission",
                "reason": "gateway-unavailable",
                "problem": "not-running",
            },
        ),
        (
            (),
            ipc_errors.TARGET_NOT_FOUND,
            {
                "phase": "admission",
                "reason": "model-not-found",
                "problem": "no-models",
            },
        ),
        (("group/other",), ipc_errors.TARGET_NOT_FOUND, None),
    ],
    ids=["gateway-offline", "model-missing", "model-absent-nonempty-catalog"],
)
@pytest.mark.parametrize("durable", [False, True], ids=["direct", "coordinator"])
def test_routine_add_preserves_logical_model_launch_error(
    real_rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    models,
    code: str,
    data: dict[str, str] | None,
    durable: bool,
) -> None:
    app, launcher = real_rig
    enable_routines(app, tmp_path)
    app.handle("agent.create", {"name": "duty-worker"})
    provider = Provider()
    app.model_provider = provider
    target = {"name": "duty-worker"}
    status = app.handle("agent.model.status", target, _trusted_message_origin="ipc")
    app.handle(
        "agent.model.configure",
        {
            **target,
            "operationId": "configure-duty-model",
            "expectedCellRevision": status["cell"]["revision"],
            "expectedBindingRevision": 0,
            "configuration": {
                "harness": "pi",
                "model": "group/work",
            },
        },
        _trusted_message_origin="ipc",
    )
    provider.models = models
    attempts = []

    def start(spec):
        try:
            compose_daemon_worker_launch(
                registry=None,
                mobe_home=tmp_path,
                spec=spec,
                channel=None,
                environ={},
                app=app,
            )
        except DaemonRequestError as error:
            attempts.append(error.code)
            raise
        raise AssertionError("model launch composition unexpectedly succeeded")

    monkeypatch.setattr(launcher, "start", start)
    coordinator = (
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch) if durable else None
    )
    params = {
        "yaml": _owned_yaml(app, harness="pi", model="group/work"),
        "actor": "user:op",
        "operationId": "add-duty-model",
    }
    service = app._routine_service.service
    first = _failure(app, "routine.add", params)
    assert attempts and set(attempts) == {code}
    assert service.read_routine("duty") is None
    if coordinator is not None:
        projection = coordinator.projection(params["operationId"])
        assert projection.error_code == code
        assert projection.error_data == ()
        assert coordinator.close()
        attempt_count = len(attempts)
        _use_lifecycle_callbacks(app, tmp_path, monkeypatch)
        replay = _failure(app, "routine.add", params)
        assert (replay.code, str(replay), replay.data) == (
            first.code,
            str(first),
            first.data,
        )
        assert len(attempts) == attempt_count
        assert service.read_routine("duty") is None
    assert (first.code, first.data) == (code, None if durable else data)


@pytest.mark.parametrize(
    ("code", "data"),
    [
        (ipc_errors.SERVICE_UNAVAILABLE, {"lastError": "refused"}),
        (ipc_errors.TARGET_NOT_FOUND, {"lastError": "refused"}),
        (ipc_errors.SERVICE_UNAVAILABLE, {"phase": "validate", "reason": "gateway-unavailable"}),
        (ipc_errors.TARGET_NOT_FOUND, {"phase": "validate", "reason": "model-not-found"}),
    ],
    ids=["gateway-launch", "missing-launch", "gateway-save", "missing-save"],
)
def test_routine_add_rejects_extra_model_launch_error_data(code: str, data: dict[str, str]) -> None:
    app = ProxyApp(error=DaemonRequestError(code, "launch refused", {**data, "extra": True}))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "routine.add", params_for("routine.add"))
    assert (caught.value.code, str(caught.value), caught.value.data) == (
        ipc_errors.DAEMON_ERROR,
        "routine.add error data violates its declared schema",
        None,
    )


@pytest.mark.parametrize(
    "code",
    [
        PAC_GRAPH_NOT_OWNER,
        "PAC_GRAPH_OVERLOADED",
        "PAC_GRAPH_PENDING",
        "PAC_GRAPH_NOT_FOUND",
        "RuntimeError",
    ],
)
def test_real_coordinator_remove_closes_graph_or_restores_routine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    app = application(tmp_path)
    enable_routines(app, tmp_path)
    enable_routine_coordinator(app, tmp_path)
    coordinator_port = app._routine_coordinator
    assert isinstance(coordinator_port, RoutineCoordinatorAdapter)
    coordinator = coordinator_port.coordinator
    app.agents.create("foo")
    actor = address(app, "foo")
    assert app.handle(
        "routine.add", {"yaml": _scheduled_routine("duty", actor), "actor": "user:op"}
    )["enabled"]
    routine_port = app._routine_service
    assert isinstance(routine_port, RoutineServiceAdapter)
    service = routine_port.service
    store = service._projection
    graph_db = tmp_path / "graph.sqlite3"
    graph_store = PacGraphStore(graph_db)
    try:
        graph_id = create_graph(graph_store, name="in-flight", created_by="user:other")[
            "graphId"
        ]
    finally:
        graph_store.close()
    if code == "PAC_GRAPH_NOT_FOUND":
        graph_id = "missing-graph"
    store.put_in_flight(
        routine="duty",
        task_uuid="task-1",
        run_id=graph_id,
        target=actor,
        started_at_ms=1,
    )
    authority = PacGraphAuthority(graph_db, NullSender(), actor_host_fallback=standalone_actor_host_registry)
    calls = []
    pending = []
    failures = []

    def hold(command):
        pending.append(command.correlation_id)
        return AdmissionResult.ACCEPTED

    def close_graph(graph_id, *, actor):
        calls.append(
            (
                graph_id,
                actor,
                store.removal_reservation("duty"),
                service.status(name="duty")["enabled"],
            )
        )
        if code == "RuntimeError":
            raise RuntimeError("isolated graph failure marker")
        return authority.close_graph(graph_id, actor=actor)

    params = {"name": "duty", "actor": "user:op", "operationId": "remove-flight"}
    try:
        with monkeypatch.context() as isolated:
            isolated.setattr(
                app, "_pac_graph_authority", SimpleNamespace(close_graph=close_graph)
            )
            if code == "PAC_GRAPH_OVERLOADED":
                isolated.setattr(authority, "_completion_capacity", 0)
            elif code == "PAC_GRAPH_PENDING":
                isolated.setattr(authority, "_handle", SimpleNamespace(tell=hold))
                isolated.setattr(authority, "_call_timeout", 0.0)
            if code == "PAC_GRAPH_NOT_FOUND":
                result = {"name": "duty", "removed": True}
                assert app.handle("routine.remove", params) == result
                assert app.handle("routine.remove", params) == result
                assert service.read_routine("duty") is None
            else:
                failures.append(_failure(app, "routine.remove", params))
                projection = coordinator.projection("remove-flight")
                assert projection.error_code == code
                assert projection.error_data == ()
                assert coordinator.close()
                enable_routine_coordinator(app, tmp_path)
                failures.append(_failure(app, "routine.remove", params))
                assert service.status(name="duty")["enabled"] is True
            assert store.removal_reservation("duty") is None
            assert len(calls) == 1
            called_graph, owner, reservation, enabled = calls[0]
            assert (called_graph, owner, enabled) == (graph_id, "user:op", False)
            assert reservation.reservation_id == "remove-flight"
            if code == "PAC_GRAPH_NOT_FOUND":
                return
            if code == "RuntimeError":
                expected = (
                    ipc_errors.DAEMON_ERROR,
                    "routine.remove handler raised an undeclared error code",
                    None,
                )
            elif code == "PAC_GRAPH_PENDING":
                (correlation_id,) = pending
                expected = (
                    code,
                    f"PAC graph operation remains unsettled: {correlation_id}",
                    None,
                )
            else:
                detail = {
                    PAC_GRAPH_NOT_OWNER: "only the graph owner can close it",
                    "PAC_GRAPH_OVERLOADED": "PAC graph authority is closing or full",
                }[code]
                expected = (code, detail, None)
            assert [(error.code, str(error), error.data) for error in failures] == [
                expected,
                expected,
            ]
    finally:
        assert authority.close()
