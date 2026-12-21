"""IPC declarations bound to the workflow state and history status producer."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import WorkflowPort
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from . import state_schemas as schemas


def _spec(
    name: str,
    params: dict[str, Any],
    result: dict[str, Any],
    errors: tuple[MethodError, ...],
    *,
    mutates: bool,
) -> MethodSpec:
    return MethodSpec(
        name=name,
        owner="daemon.workflow",
        params_schema=params,
        result_schema=result,
        errors=errors,
        mode="unary",
        mutates=mutates,
        retry="never" if mutates else "safe",
        audience=("local-operator", "bound-agent"),
        http_exposed=False,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(
            mode="never" if mutates else "safe", scope=name
        ),
    )


INVALID_ARGUMENT = MethodError(ipc_errors.INVALID_ARGUMENT)
DAEMON_RESTORING = MethodError(ipc_errors.DAEMON_RESTORING)
DAEMON_ERROR = MethodError(ipc_errors.DAEMON_ERROR)
PRINCIPAL_UNVERIFIED = MethodError(
    "PAC_PRINCIPAL_UNVERIFIED", schemas.PRINCIPAL_DATA
)
WORKFLOW_UNAVAILABLE = MethodError(ipc_errors.WORKFLOW_UNAVAILABLE)
WORKFLOW_NOT_FOUND = MethodError("WORKFLOW_NOT_FOUND")
CALLER_NOT_AUTHORIZED = MethodError(ipc_errors.CALLER_NOT_AUTHORIZED)
RECEIPT_MISMATCH = MethodError("WORKFLOW_WORKER_RECEIPT_MISMATCH")

WORKFLOW_STATUS = _spec(
    "workflow.status",
    schemas.RUN_ID_PARAMS,
    schemas.STATUS_RESULT,
    (
        PRINCIPAL_UNVERIFIED,
        INVALID_ARGUMENT,
        WORKFLOW_UNAVAILABLE,
        WORKFLOW_NOT_FOUND,
        CALLER_NOT_AUTHORIZED,
        RECEIPT_MISMATCH,
        DAEMON_RESTORING,
        DAEMON_ERROR,
    ),
    mutates=False,
)
WORKFLOW_NODE_INSPECT = _spec(
    "workflow.node.inspect",
    schemas.NODE_INSPECT_PARAMS,
    schemas.NODE_INSPECT_RESULT,
    (
        PRINCIPAL_UNVERIFIED,
        INVALID_ARGUMENT,
        WORKFLOW_UNAVAILABLE,
        WORKFLOW_NOT_FOUND,
        MethodError("WORKFLOW_NODE_NOT_FOUND"),
        CALLER_NOT_AUTHORIZED,
        MethodError("WORKFLOW_REMOTE_INVALID"),
        RECEIPT_MISMATCH,
        DAEMON_RESTORING,
        DAEMON_ERROR,
    ),
    mutates=False,
)
WORKFLOW_CANCEL = _spec(
    "workflow.cancel",
    schemas.RUN_ID_PARAMS,
    schemas.STATUS_RESULT,
    (
        PRINCIPAL_UNVERIFIED,
        INVALID_ARGUMENT,
        WORKFLOW_UNAVAILABLE,
        MethodError("WORKFLOW_NOT_OWNER"),
        WORKFLOW_NOT_FOUND,
        MethodError("PAC_GRAPH_OVERLOADED"),
        MethodError("PAC_GRAPH_PENDING"),
        RECEIPT_MISMATCH,
        DAEMON_RESTORING,
        DAEMON_ERROR,
    ),
    mutates=True,
)
WORKFLOW_HISTORY_STATUS = _spec(
    "workflow.history.status",
    schemas.RUN_ID_PARAMS,
    schemas.HISTORY_STATUS_RESULT,
    (
        PRINCIPAL_UNVERIFIED,
        INVALID_ARGUMENT,
        WORKFLOW_NOT_FOUND,
        DAEMON_RESTORING,
        DAEMON_ERROR,
    ),
    mutates=False,
)


def _handle_workflow_status(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_status_group("workflow.status", dict(params))


def _handle_workflow_node_inspect(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_status_group("workflow.node.inspect", dict(params))


def _handle_workflow_cancel(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_status_group("workflow.cancel", dict(params))


def _handle_workflow_history_status(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_status_group(
        "workflow.history.status", dict(params)
    )


BINDINGS = (
    (WORKFLOW_STATUS, _handle_workflow_status),
    (WORKFLOW_NODE_INSPECT, _handle_workflow_node_inspect),
    (WORKFLOW_CANCEL, _handle_workflow_cancel),
    (WORKFLOW_HISTORY_STATUS, _handle_workflow_history_status),
)
