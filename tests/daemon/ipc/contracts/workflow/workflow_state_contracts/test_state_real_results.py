"""Real B5b workflow state producer controls and registered invocation tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    pin_owner,
)
from tests.support.golden.app import (
    ALPHA,
    BETA,
    OWNER_USER,
    GoldenDaemon,
    golden_daemon as golden_daemon,
)

from .support import (
    caller_claims,
    record_progress_event,
    remote_inspect_fixture,
    single_node_workflow_yaml,
    start_live_workflow,
    two_node_workflow_yaml,
)


def _node(status: dict[str, Any], node_id: str) -> dict[str, Any]:
    return next(node for node in status["nodes"] if node["nodeId"] == node_id)


def test_real_status_producer_control_for_owner_creator_and_participants(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=two_node_workflow_yaml(ALPHA, BETA),
        starter=caller_claims("alpha"),
        operation_key="status-control-multi",
    )

    owner_status = app._ipc_workflow_status_group(
        "workflow.status", {"actor": OWNER_USER, "runId": run_id}
    )
    creator_status = app._ipc_workflow_status_group(
        "workflow.status", {**caller_claims("alpha"), "runId": run_id}
    )
    participant_status = app._ipc_workflow_status_group(
        "workflow.status", {**caller_claims("beta"), "runId": run_id}
    )

    assert owner_status == creator_status == participant_status
    assert owner_status["runId"] == run_id
    assert owner_status["graphId"] == run_id
    assert owner_status["backend"] == "pac"
    assert owner_status["state"] == "running"
    assert owner_status["sender"] == ALPHA
    assert owner_status["edges"] == [
        {"from": "step-a", "to": "step-b", "kind": "forward"}
    ]
    assert {node["nodeId"] for node in owner_status["nodes"]} == {
        "step-a",
        "step-b",
    }
    assert _node(owner_status, "step-a")["state"] == "requested"
    assert _node(owner_status, "step-b")["state"] == "pending"
    assert owner_status["roster"]["graphId"] == run_id
    assert owner_status["rosterDigest"] == owner_status["roster"]["digest"]


def test_real_status_registered_matches_producer_across_lifecycle_and_visibility(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=two_node_workflow_yaml(ALPHA, BETA),
        starter=caller_claims("alpha"),
        operation_key="status-registered-multi",
    )

    for params in (
        {"actor": OWNER_USER, "runId": run_id},
        {**caller_claims("alpha"), "runId": run_id},
        {**caller_claims("beta"), "runId": run_id},
    ):
        expected = app._ipc_workflow_status_group(
            "workflow.status", dict(params)
        )
        assert METHOD_REGISTRY.invoke(app, "workflow.status", params) == expected
        assert app.handle("workflow.status", params) == expected

    step_a = _node(
        app._ipc_workflow_status_group(
            "workflow.status", {"actor": OWNER_USER, "runId": run_id}
        ),
        "step-a",
    )
    app.handle(
        "workflow.complete",
        {
            **caller_claims("alpha"),
            "graphId": run_id,
            "nodeId": "step-a",
            "requestId": step_a["requestId"],
            "reasonRef": "result:step-a",
            "outputText": "alpha finished",
        },
    )
    daemon.workflow_tick()
    step_b = _node(
        app._ipc_workflow_status_group(
            "workflow.status", {"actor": OWNER_USER, "runId": run_id}
        ),
        "step-b",
    )
    app.handle(
        "workflow.complete",
        {
            **caller_claims("beta"),
            "graphId": run_id,
            "nodeId": "step-b",
            "requestId": step_b["requestId"],
            "reasonRef": "result:step-b",
            "outputText": "beta finished",
        },
    )
    daemon.workflow_tick()

    expected_completed = app._ipc_workflow_status_group(
        "workflow.status", {"actor": OWNER_USER, "runId": run_id}
    )
    assert expected_completed["state"] == "completed"
    assert expected_completed["workerCleanup"] == "complete"
    assert _node(expected_completed, "step-a")["outputText"] == "alpha finished"
    assert (
        METHOD_REGISTRY.invoke(
            app, "workflow.status", {"actor": OWNER_USER, "runId": run_id}
        )
        == expected_completed
    )


def test_real_cancel_producer_control_for_running_repeat_and_completed(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    running_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="cancel-running"),
        operation_key="cancel-control-running",
    )
    cancelled = app._ipc_workflow_status_group(
        "workflow.cancel", {"actor": OWNER_USER, "runId": running_id}
    )
    repeated = app._ipc_workflow_status_group(
        "workflow.cancel", {"actor": OWNER_USER, "runId": running_id}
    )
    assert cancelled["state"] == "cancelled"
    assert cancelled["closedAtMs"] is not None
    assert cancelled["reasonRef"] == "workflow:cancelled"
    assert cancelled["workerCleanup"] == "complete"
    assert repeated == cancelled

    done_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="cancel-completed"),
        operation_key="cancel-control-done",
    )
    status = app._ipc_workflow_status_group(
        "workflow.status", {"actor": OWNER_USER, "runId": done_id}
    )
    app.handle(
        "workflow.complete",
        {
            **caller_claims("beta"),
            "graphId": done_id,
            "nodeId": "work",
            "requestId": _node(status, "work")["requestId"],
            "reasonRef": "result:done",
        },
    )
    daemon.workflow_tick()
    after_complete = app._ipc_workflow_status_group(
        "workflow.cancel", {"actor": OWNER_USER, "runId": done_id}
    )
    assert after_complete["state"] == "completed"


def test_real_cancel_registered_matches_producer_including_bound_owner_cutover(
    golden_daemon: Callable[..., GoldenDaemon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app

    pre_cutover_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="pre-cutover"),
        operation_key="cancel-pre-cutover",
    )
    pin_owner(app, monkeypatch)
    post_cutover_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="post-cutover"),
        operation_key="cancel-post-cutover",
    )

    pre_result = METHOD_REGISTRY.invoke(
        app, "workflow.cancel", {"actor": OWNER_USER, "runId": pre_cutover_id}
    )
    post_result = METHOD_REGISTRY.invoke(
        app, "workflow.cancel", {"actor": OWNER_USER, "runId": post_cutover_id}
    )

    assert pre_result["state"] == "cancelled"
    assert pre_result["sender"] == OWNER_USER
    assert post_result["state"] == "cancelled"
    assert post_result["sender"] == BOUND_TARGET
    assert (
        app._ipc_workflow_status_group(
            "workflow.status", {"actor": OWNER_USER, "runId": pre_cutover_id}
        )
        == pre_result
    )
    assert (
        app._ipc_workflow_status_group(
            "workflow.status", {"actor": OWNER_USER, "runId": post_cutover_id}
        )
        == post_result
    )


def test_real_local_inspect_producer_control_with_progress_and_output(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=two_node_workflow_yaml(ALPHA, BETA, name="inspect-local"),
        starter=caller_claims("alpha"),
        operation_key="inspect-local-control",
    )
    status = app._ipc_workflow_status_group(
        "workflow.status", {"actor": OWNER_USER, "runId": run_id}
    )
    step_a = _node(status, "step-a")
    recorded = record_progress_event(
        daemon,
        graph_id=run_id,
        delivery_id=str(step_a["messageId"]),
        actor=ALPHA,
        seq=0,
        summary="inspecting progress",
    )

    owner_view = app._ipc_workflow_status_group(
        "workflow.node.inspect",
        {"actor": OWNER_USER, "runId": run_id, "target": "step-a"},
    )
    creator_view = app._ipc_workflow_status_group(
        "workflow.node.inspect",
        {**caller_claims("alpha"), "runId": run_id, "target": "step-a"},
    )
    creator_other_node = app._ipc_workflow_status_group(
        "workflow.node.inspect",
        {**caller_claims("alpha"), "runId": run_id, "target": "step-b"},
    )
    node_owner_view = app._ipc_workflow_status_group(
        "workflow.node.inspect",
        {**caller_claims("beta"), "runId": run_id, "target": "step-b"},
    )

    assert owner_view == creator_view
    assert owner_view["schemaVersion"] == 2
    assert owner_view["backend"] == "pac"
    assert owner_view["graphId"] == run_id
    assert owner_view["runId"] == run_id
    assert owner_view["target"] == "step-a"
    assert owner_view["node"] == owner_view["tracking"]
    assert owner_view["identityAvailable"] is True
    assert owner_view["deliveries"][0]["deliveryId"] == step_a["messageId"]
    assert owner_view["progress"] == {
        "events": [recorded],
        "gaps": False,
        "truncated": False,
    }
    assert creator_other_node == node_owner_view
    assert node_owner_view["identityAvailable"] is False
    assert node_owner_view["deliveries"] == []


def test_real_local_inspect_registered_matches_producer_with_progress_and_output(
    golden_daemon: Callable[..., GoldenDaemon],
) -> None:
    daemon = golden_daemon()
    daemon.enable_workflows()
    app = daemon.app
    run_id = start_live_workflow(
        daemon,
        yaml_text=single_node_workflow_yaml(BETA, name="inspect-registered"),
        operation_key="inspect-local-registered",
    )
    status = app._ipc_workflow_status_group(
        "workflow.status", {"actor": OWNER_USER, "runId": run_id}
    )
    work = _node(status, "work")
    record_progress_event(
        daemon,
        graph_id=run_id,
        delivery_id=str(work["messageId"]),
        actor=BETA,
        seq=0,
        summary="running tool",
    )

    owner_params = {"actor": OWNER_USER, "runId": run_id, "target": "work"}
    worker_params = {**caller_claims("beta"), "runId": run_id, "target": "work"}
    expected_running = app._ipc_workflow_status_group(
        "workflow.node.inspect", dict(owner_params)
    )
    assert (
        METHOD_REGISTRY.invoke(app, "workflow.node.inspect", owner_params)
        == expected_running
    )
    assert (
        METHOD_REGISTRY.invoke(app, "workflow.node.inspect", worker_params)
        == expected_running
    )

    app.handle(
        "workflow.complete",
        {
            **caller_claims("beta"),
            "graphId": run_id,
            "nodeId": "work",
            "requestId": work["requestId"],
            "reasonRef": "result:work",
            "outputText": "completed body",
        },
    )
    daemon.workflow_tick()
    expected_done = app._ipc_workflow_status_group(
        "workflow.node.inspect", dict(owner_params)
    )
    assert expected_done["results"]["outputText"] == "completed body"
    assert expected_done["workerCleanup"] == "complete"
    assert (
        METHOD_REGISTRY.invoke(app, "workflow.node.inspect", owner_params)
        == expected_done
    )


def test_real_remote_inspect_producer_control_reachable_and_unavailable(
    golden_daemon: Callable[..., GoldenDaemon],
    tmp_path: Path,
    actor_host: Any,
) -> None:
    daemon = golden_daemon()
    with remote_inspect_fixture(daemon, tmp_path, actor_host) as (
        _origin,
        executor_app,
        mesh,
        graph_id,
        grant,
    ):
        params = {**caller_claims("beta"), "runId": graph_id, "target": "work"}
        reachable = executor_app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(params)
        )
        assert reachable["ok"] is True
        assert reachable["graphId"] == graph_id
        assert reachable["requestId"] == grant["requestId"]
        assert reachable["node"]["nodeId"] == "work"
        assert reachable["state"] == "running"
        assert reachable["sender"] == OWNER_USER
        assert reachable["current"] is True
        assert reachable["return"] == {"returnState": "not-submitted"}

        mesh.drop = True
        executor_app._remote_workflow.wire.stop()
        unavailable = executor_app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(params)
        )
        assert unavailable == {
            "ok": True,
            "graphId": graph_id,
            "requestId": grant["requestId"],
            "current": None,
            "authorityAvailable": False,
            "return": {"returnState": "not-submitted"},
        }


def test_real_remote_inspect_registered_matches_producer_reachable_and_unavailable(
    golden_daemon: Callable[..., GoldenDaemon],
    tmp_path: Path,
    actor_host: Any,
) -> None:
    daemon = golden_daemon()
    with remote_inspect_fixture(daemon, tmp_path, actor_host) as (
        _origin,
        executor_app,
        mesh,
        graph_id,
        _grant,
    ):
        params = {**caller_claims("beta"), "runId": graph_id, "target": "work"}
        expected_reachable = executor_app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(params)
        )
        assert (
            METHOD_REGISTRY.invoke(
                executor_app, "workflow.node.inspect", params
            )
            == expected_reachable
        )

        mesh.drop = True
        executor_app._remote_workflow.wire.stop()
        expected_unavailable = executor_app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(params)
        )
        assert (
            METHOD_REGISTRY.invoke(
                executor_app, "workflow.node.inspect", params
            )
            == expected_unavailable
        )


def test_real_remote_inspect_falls_back_to_local_graph_when_no_grant_matches(
    golden_daemon: Callable[..., GoldenDaemon],
    tmp_path: Path,
    actor_host: Any,
) -> None:
    daemon = golden_daemon()
    with remote_inspect_fixture(daemon, tmp_path, actor_host) as (
        _origin,
        executor_app,
        _mesh,
        _remote_graph_id,
        _grant,
    ):
        local_id = start_live_workflow(
            daemon,
            yaml_text=single_node_workflow_yaml(BETA, name="local-alongside"),
            operation_key="local-alongside-remote",
        )
        params = {**caller_claims("beta"), "runId": local_id, "target": "work"}
        expected = executor_app._ipc_workflow_status_group(
            "workflow.node.inspect", dict(params)
        )
        assert expected["schemaVersion"] == 2
        assert expected["backend"] == "pac"
        assert (
            METHOD_REGISTRY.invoke(
                executor_app, "workflow.node.inspect", params
            )
            == expected
        )
