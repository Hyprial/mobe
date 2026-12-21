"""IPC declarations bound to the established workflow producer methods."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import WorkflowPort
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ..address_errors import AGENT_ADDRESS_RETIRED_ERROR
from . import control_schemas as schemas


def _spec(name: str, params: dict[str, Any], result: dict[str, Any], errors: tuple[MethodError, ...], *, mutates: bool) -> MethodSpec:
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
        idempotency=IdempotencySpec(mode="never" if mutates else "safe", scope=name),
    )


INVALID_ARGUMENT = MethodError(ipc_errors.INVALID_ARGUMENT)
ADMISSION_INVALID_ARGUMENT = MethodError(ipc_errors.INVALID_ARGUMENT, schemas.SENDER_DATA)
DAEMON_ERROR = MethodError(ipc_errors.DAEMON_ERROR)
PRINCIPAL_UNVERIFIED = MethodError("PAC_PRINCIPAL_UNVERIFIED", schemas.PRINCIPAL_DATA)
EXPANSION_INVALID = MethodError("PAC_EXPANSION_INVALID", schemas.EXPANSION_ERROR_DATA)
EXPANSION_POLICY_UNAVAILABLE = MethodError("PAC_EXPANSION_POLICY_UNAVAILABLE", schemas.EXPANSION_ERROR_DATA)
WORKTREE_PREPARE_FAILED = MethodError("PAC_WORKTREE_PREPARE_FAILED", schemas.WORKTREE_BASE_DATA)
WORKTREE_IDENTITY_MISMATCH = MethodError("PAC_WORKTREE_IDENTITY_MISMATCH", schemas.WORKTREE_BASE_DATA)
WORKFLOW_ARTIFACT_CHANGED = MethodError("WORKFLOW_ARTIFACT_CHANGED")
WORKFLOW_ARTIFACT_UNAVAILABLE = MethodError("WORKFLOW_ARTIFACT_UNAVAILABLE")
WORKFLOW_NOT_OWNER = MethodError("WORKFLOW_NOT_OWNER")
GRAPH_OVERLOADED = MethodError("PAC_GRAPH_OVERLOADED")
GRAPH_PENDING = MethodError("PAC_GRAPH_PENDING")
GRAPH_PENDING_WITH_CORRELATION = MethodError("PAC_GRAPH_PENDING", schemas.CORRELATION_DATA)
SENDER_UNRESOLVED = MethodError(ipc_errors.SENDER_UNRESOLVED, schemas.SENDER_DATA)
AMBIGUOUS_TARGET = MethodError(ipc_errors.AMBIGUOUS_TARGET, schemas.AMBIGUOUS_TARGET_DATA)
TARGET_UNRESOLVED = MethodError(ipc_errors.TARGET_UNRESOLVED, schemas.TARGET_UNRESOLVED_DATA)
DISPATCH_ROLE_MISMATCH = MethodError(ipc_errors.DISPATCH_ROLE_MISMATCH, schemas.DISPATCH_ROLE_DATA)

DISPATCH_MATRIX_RESOLVE = _spec(
    "dispatch.matrix.resolve", schemas.DISPATCH_PARAMS, schemas.DISPATCH_RESULT,
    (INVALID_ARGUMENT, DAEMON_ERROR), mutates=False,
)
WORKFLOW_REMOTE_CURRENT = _spec(
    "workflow.remote.current", schemas.REMOTE_CURRENT_PARAMS, schemas.REMOTE_CURRENT_RESULT,
    (
        INVALID_ARGUMENT,
        MethodError("WORKFLOW_REMOTE_UNAVAILABLE"),
        MethodError("WORKFLOW_REMOTE_INVALID"),
        MethodError(ipc_errors.CALLER_NOT_AUTHORIZED),
        DAEMON_ERROR,
    ), mutates=False,
)
WORKFLOW_WORKER_ERRORS = (
    INVALID_ARGUMENT,
    MethodError(ipc_errors.WORKFLOW_UNAVAILABLE),
    PRINCIPAL_UNVERIFIED,
    MethodError("WORKFLOW_NOT_FOUND"),
    WORKFLOW_NOT_OWNER,
    MethodError("WORKFLOW_BORROWED_ACTOR"),
    MethodError("WORKFLOW_WORKER_NOT_FOUND"),
    MethodError("WORKFLOW_WORKER_RECEIPT_MISMATCH"),
    GRAPH_OVERLOADED,
    GRAPH_PENDING,
    DAEMON_ERROR,
)
WORKFLOW_WORKER_STOP = _spec(
    "workflow.worker.stop", schemas.WORKER_PARAMS, schemas.STATUS,
    WORKFLOW_WORKER_ERRORS, mutates=True,
)
WORKFLOW_WORKER_RESTART = _spec(
    "workflow.worker.restart", schemas.WORKER_PARAMS, schemas.STATUS,
    (
        *WORKFLOW_WORKER_ERRORS,
        MethodError("WORKFLOW_DEADLINE_EXPIRED"), MethodError("PAC_GRAPH_CLOSED"),
        WORKFLOW_ARTIFACT_CHANGED, WORKFLOW_ARTIFACT_UNAVAILABLE,
    ), mutates=True,
)

WORKFLOW_START = _spec(
    "workflow.start", schemas.START_PARAMS, schemas.START_RESULT,
    (
        ADMISSION_INVALID_ARGUMENT, MethodError(ipc_errors.WORKFLOW_UNAVAILABLE), PRINCIPAL_UNVERIFIED,
        MethodError("WORKFLOW_SCHEMA_ERROR"), MethodError("WORKFLOW_OPERATION_CONFLICT"),
        WORKFLOW_ARTIFACT_CHANGED, WORKFLOW_ARTIFACT_UNAVAILABLE,
        MethodError("WORKFLOW_NOT_FOUND"), MethodError("WORKFLOW_WORKER_RECEIPT_MISMATCH"),
        GRAPH_OVERLOADED, GRAPH_PENDING,
        MethodError("PAC_EXPANSION_INVALID"), MethodError("PAC_EXPANSION_POLICY_UNAVAILABLE"),
        SENDER_UNRESOLVED, AMBIGUOUS_TARGET, TARGET_UNRESOLVED,
        AGENT_ADDRESS_RETIRED_ERROR, DISPATCH_ROLE_MISMATCH,
        MethodError(ipc_errors.USER_AGENT_IMMUTABLE),
        MethodError("WORKFLOW_REMOTE_UNAVAILABLE"), MethodError("WORKFLOW_REMOTE_INVALID"),
        MethodError("WORKFLOW_REMOTE_OWNER_UNSUPPORTED"), WORKFLOW_NOT_OWNER,
        MethodError("WORKFLOW_REMOTE_ACTOR_NOT_FOUND"), DAEMON_ERROR,
    ), mutates=True,
)
WORKFLOW_PLAN = _spec(
    "workflow.plan", schemas.PLAN_PARAMS, schemas.PLAN_RESULT,
    (
        ADMISSION_INVALID_ARGUMENT, PRINCIPAL_UNVERIFIED, MethodError("WORKFLOW_SCHEMA_ERROR"),
        EXPANSION_INVALID, EXPANSION_POLICY_UNAVAILABLE,
        SENDER_UNRESOLVED, AMBIGUOUS_TARGET, TARGET_UNRESOLVED,
        AGENT_ADDRESS_RETIRED_ERROR, DISPATCH_ROLE_MISMATCH,
        MethodError(ipc_errors.USER_AGENT_IMMUTABLE),
        MethodError("WORKFLOW_REMOTE_UNAVAILABLE"), MethodError("WORKFLOW_REMOTE_INVALID"),
        MethodError("WORKFLOW_REMOTE_OWNER_UNSUPPORTED"), WORKFLOW_NOT_OWNER,
        MethodError("WORKFLOW_REMOTE_ACTOR_NOT_FOUND"), DAEMON_ERROR,
    ), mutates=False,
)
WORKFLOW_EXPANSION_PLAN = _spec(
    "workflow.expansion.plan", schemas.EXPANSION_PLAN_PARAMS, schemas.EXPANSION_RESULT,
    (
        ADMISSION_INVALID_ARGUMENT, PRINCIPAL_UNVERIFIED, MethodError(ipc_errors.CALLER_NOT_AUTHORIZED),
        MethodError("WORKFLOW_REQUEST_STALE"), MethodError("WORKFLOW_DEADLINE_EXPIRED"),
        WORKFLOW_NOT_OWNER, MethodError("WORKFLOW_NOT_FOUND"),
        WORKFLOW_ARTIFACT_CHANGED, WORKFLOW_ARTIFACT_UNAVAILABLE,
        MethodError("WORKFLOW_REMOTE_UNAVAILABLE"), MethodError("WORKFLOW_REMOTE_INVALID", schemas.EXPANSION_ERROR_DATA),
        MethodError("WORKFLOW_REMOTE_OWNER_UNSUPPORTED"), MethodError("WORKFLOW_REMOTE_ACTOR_NOT_FOUND"),
        EXPANSION_INVALID, EXPANSION_POLICY_UNAVAILABLE,
        MethodError("PAC_GRAPH_CLOSED"), GRAPH_OVERLOADED, GRAPH_PENDING_WITH_CORRELATION,
        WORKTREE_PREPARE_FAILED, WORKTREE_IDENTITY_MISMATCH,
        SENDER_UNRESOLVED, AMBIGUOUS_TARGET, TARGET_UNRESOLVED,
        AGENT_ADDRESS_RETIRED_ERROR, DISPATCH_ROLE_MISMATCH,
        MethodError(ipc_errors.USER_AGENT_IMMUTABLE), DAEMON_ERROR,
    ), mutates=False,
)

WORKFLOW_COMPLETE_ERRORS = (
    ADMISSION_INVALID_ARGUMENT, MethodError(ipc_errors.WORKFLOW_UNAVAILABLE), PRINCIPAL_UNVERIFIED,
    MethodError(ipc_errors.CALLER_NOT_AUTHORIZED), MethodError("WORKFLOW_NOT_FOUND"),
    WORKFLOW_NOT_OWNER, MethodError("WORKFLOW_REQUEST_STALE"),
    MethodError("WORKFLOW_DEADLINE_EXPIRED"), MethodError("WORKFLOW_OUTPUT_INVALID"),
    MethodError("WORKFLOW_OUTCOME_CONFLICT"), MethodError("WORKFLOW_OPERATION_CONFLICT"),
    WORKFLOW_ARTIFACT_CHANGED, WORKFLOW_ARTIFACT_UNAVAILABLE,
    MethodError("WORKFLOW_WORKER_RECEIPT_MISMATCH"), MethodError("WORKFLOW_REMOTE_UNAVAILABLE"),
    MethodError("WORKFLOW_REMOTE_INVALID", schemas.EXPANSION_ERROR_DATA),
    MethodError("WORKFLOW_REMOTE_OWNER_UNSUPPORTED"), MethodError("WORKFLOW_REMOTE_ACTOR_NOT_FOUND"),
    MethodError("PAC_GRAPH_NOT_FOUND"), MethodError("PAC_GRAPH_CLOSED"),
    MethodError("PAC_GRAPH_NOT_ACTIVE"), GRAPH_OVERLOADED,
    GRAPH_PENDING_WITH_CORRELATION, MethodError("PAC_NODE_NOT_FOUND"),
    MethodError("PAC_FLAG_NOT_OWNER", schemas.FLAG_NOT_OWNER_DATA), MethodError("PAC_FLAG_ALREADY_SET"),
    EXPANSION_INVALID, EXPANSION_POLICY_UNAVAILABLE, WORKTREE_PREPARE_FAILED,
    WORKTREE_IDENTITY_MISMATCH,
    MethodError("PAC_EXPANSION_SYSTEM_NODE"), MethodError("PAC_EXPANSION_ALREADY_BOUND"),
    MethodError("PAC_PRINCIPAL_SHAPE_INVALID", schemas.PRINCIPAL_SHAPE_DATA),
    SENDER_UNRESOLVED, AMBIGUOUS_TARGET, TARGET_UNRESOLVED,
    AGENT_ADDRESS_RETIRED_ERROR, DISPATCH_ROLE_MISMATCH,
    MethodError(ipc_errors.USER_AGENT_IMMUTABLE), MethodError("INVALID_RESPONSE"), DAEMON_ERROR,
)
WORKFLOW_FAIL_ERRORS = (
    INVALID_ARGUMENT, MethodError(ipc_errors.WORKFLOW_UNAVAILABLE), PRINCIPAL_UNVERIFIED,
    MethodError(ipc_errors.CALLER_NOT_AUTHORIZED), MethodError("WORKFLOW_NOT_FOUND"),
    WORKFLOW_NOT_OWNER, MethodError("WORKFLOW_REQUEST_STALE"),
    MethodError("WORKFLOW_OUTPUT_INVALID"), MethodError("WORKFLOW_OUTCOME_CONFLICT"),
    MethodError("WORKFLOW_WORKER_RECEIPT_MISMATCH"), MethodError("WORKFLOW_REMOTE_UNAVAILABLE"),
    MethodError("WORKFLOW_REMOTE_INVALID"),
    MethodError("PAC_GRAPH_NOT_FOUND"), GRAPH_OVERLOADED,
    GRAPH_PENDING_WITH_CORRELATION, MethodError("PAC_EXPANSION_SYSTEM_NODE"),
    EXPANSION_INVALID, MethodError("PAC_PRINCIPAL_SHAPE_INVALID", schemas.PRINCIPAL_SHAPE_DATA),
    MethodError("INVALID_RESPONSE"), DAEMON_ERROR,
)
WORKFLOW_COMPLETE = _spec(
    "workflow.complete", schemas.OUTCOME_PARAMS,
    {"oneOf": schemas.COMPLETE_RESULTS, "type": "object", "properties": {}, "additionalProperties": schemas.ANY_JSON},
    WORKFLOW_COMPLETE_ERRORS, mutates=True,
)
WORKFLOW_FAIL = _spec(
    "workflow.fail", schemas.OUTCOME_PARAMS,
    {"oneOf": schemas.FAIL_RESULTS, "type": "object", "properties": {}, "additionalProperties": schemas.ANY_JSON},
    WORKFLOW_FAIL_ERRORS, mutates=True,
)


def _handle_dispatch_matrix_resolve(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.dispatch_matrix_resolve(params)


def _handle_workflow_remote_current(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_remote_current(params)


def _handle_workflow_worker_stop(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_worker_control("workflow.worker.stop", params)


def _handle_workflow_worker_restart(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_worker_control("workflow.worker.restart", params)


def _handle_workflow_start(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_start(params)


def _handle_workflow_plan(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_plan(params)


def _handle_workflow_expansion_plan(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_expansion_plan(params)


def _handle_workflow_complete(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_complete_or_fail("workflow.complete", params)


def _handle_workflow_fail(
    app: WorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    return app.workflow_complete_or_fail("workflow.fail", params)


BINDINGS = (
    (DISPATCH_MATRIX_RESOLVE, _handle_dispatch_matrix_resolve),
    (WORKFLOW_REMOTE_CURRENT, _handle_workflow_remote_current),
    (WORKFLOW_WORKER_STOP, _handle_workflow_worker_stop),
    (WORKFLOW_WORKER_RESTART, _handle_workflow_worker_restart),
    (WORKFLOW_START, _handle_workflow_start),
    (WORKFLOW_PLAN, _handle_workflow_plan),
    (WORKFLOW_EXPANSION_PLAN, _handle_workflow_expansion_plan),
    (WORKFLOW_COMPLETE, _handle_workflow_complete),
    (WORKFLOW_FAIL, _handle_workflow_fail),
)
