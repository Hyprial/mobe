"""Declarations and legacy-compatible admission for routine add/remove/set."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import RoutineWorkflowPort
from mobe.kernel import (
    DaemonRequestError,
    IdempotencySpec,
    MethodError,
    MethodSpec,
    canonical_user_uri,
    ipc_errors,
)

from ..address_errors import AGENT_ADDRESS_RETIRED_ERROR
from ..agent.lifecycle import _STOP_ERRORS
from ..agent.start import (
    _HARNESS_ARGS_ERROR_DATA,
    _model_launch_errors,
    _start_launch_data_schema,
    _start_launch_errors,
    _start_lifecycle_errors,
    _union_error_data,
)
from . import control_schemas as schemas

BASE_ERRORS = (
    MethodError(ipc_errors.INVALID_ARGUMENT, schemas.INVALID_ARGUMENT_DATA),
    MethodError(ipc_errors.ROUTINE_UNAVAILABLE),
    MethodError("ROUTINE_NOT_FOUND"),
    MethodError("ROUTINE_OVERLOADED"),
    MethodError("ROUTINE_CLOSING"),
    MethodError("ROUTINE_COMMAND_TIMEOUT"),
    MethodError("ROUTINE_PROTOCOL_ERROR"),
    MethodError(ipc_errors.CALLER_NOT_AUTHORIZED),
    MethodError("PAC_PRINCIPAL_UNVERIFIED", schemas.PRINCIPAL_DATA),
    MethodError(ipc_errors.DAEMON_RESTORING),
    MethodError(ipc_errors.DAEMON_ERROR),
)
ADMISSION_ERRORS = (
    MethodError(ipc_errors.ROUTINE_SCHEMA_ERROR),
    MethodError(ipc_errors.USER_AGENT_IMMUTABLE),
    MethodError(ipc_errors.DISPATCH_ROLE_MISMATCH, schemas.DISPATCH_ROLE_DATA),
    MethodError(ipc_errors.SENDER_UNRESOLVED, schemas.SENDER_DATA),
    MethodError(ipc_errors.AMBIGUOUS_TARGET, schemas.AMBIGUOUS_TARGET_DATA),
    MethodError(ipc_errors.TARGET_UNRESOLVED, schemas.TARGET_UNRESOLVED_DATA),
    AGENT_ADDRESS_RETIRED_ERROR,
    MethodError(ipc_errors.INVALID_AGENT_NAME),
    MethodError("WORKFLOW_REMOTE_UNAVAILABLE"),
    MethodError("WORKFLOW_REMOTE_INVALID"),
    MethodError("WORKFLOW_NOT_OWNER"),
    MethodError("WORKFLOW_REMOTE_ACTOR_NOT_FOUND"),
)
COORDINATOR_ERRORS = (
    MethodError("ROUTINE_COORDINATOR_CONFLICT"),
    MethodError("ROUTINE_COORDINATOR_INVALID"),
    MethodError("ROUTINE_OPERATION_CONFLICT"),
    MethodError("ROUTINE_COORDINATOR_BUSY"),
    MethodError("ROUTINE_COORDINATOR_FAILED"),
)

_LAUNCH_DETAIL = {**_start_launch_data_schema(), "required": ["lastError"]}
_SHARED_ADMISSION_CODES = {ipc_errors.INVALID_AGENT_NAME, ipc_errors.SENDER_UNRESOLVED}


def _add_admission_errors() -> tuple[MethodError, ...]:
    return tuple(
        MethodError(
            error.code, schemas.object_union(schemas.SENDER_DATA, _LAUNCH_DETAIL)
        )
        if error.code == ipc_errors.SENDER_UNRESOLVED
        else MethodError(error.code, _LAUNCH_DETAIL)
        if error.code == ipc_errors.INVALID_AGENT_NAME
        else error
        for error in ADMISSION_ERRORS
    )


def _add_model_errors() -> tuple[MethodError, ...]:
    mismatch = schemas.object_schema(
        {"phase": {"const": "admission"}, "reason": {"const": "model-mismatch"}},
        ("phase", "reason"),
    )
    errors = []
    for error in _model_launch_errors():
        schema = error.data_schema or {}
        branches = schema.get("anyOf", [schema])
        if error.code in {ipc_errors.SERVICE_UNAVAILABLE, ipc_errors.TARGET_NOT_FOUND}:
            schema = _union_error_data(_LAUNCH_DETAIL, *branches)
        elif error.code == ipc_errors.MODEL_COMBINATION_UNSUPPORTED:
            schema = _union_error_data(*branches, mismatch)
        errors.append(MethodError(error.code, schema))
    return (
        *errors,
        MethodError(ipc_errors.TARGET_NOT_AUTHORIZED),
        MethodError(ipc_errors.ORG_SOURCE_UNREACHABLE),
    )


ADD_LIFECYCLE_ERRORS = (
    *(
        error
        for error in _start_lifecycle_errors()
        if error.code not in _SHARED_ADMISSION_CODES
    ),
    *(MethodError(error.code, _LAUNCH_DETAIL) for error in _start_launch_errors()),
    *_add_model_errors(),
    MethodError("AGENT_ERROR", _LAUNCH_DETAIL),
    MethodError(ipc_errors.AGENT_NOT_FOUND, _LAUNCH_DETAIL),
    MethodError(ipc_errors.AGENT_EXISTS, _LAUNCH_DETAIL),
    MethodError("AGENT_ALREADY_RUNNING", _LAUNCH_DETAIL),
    MethodError(ipc_errors.USE_ADAPTER_COMMAND),
    MethodError(
        ipc_errors.HARNESS_ARGS_INVALID,
        schemas.object_union(_HARNESS_ARGS_ERROR_DATA, _LAUNCH_DETAIL),
    ),
)

REMOVE_LIFECYCLE_ERRORS = tuple(
    error
    for error in _STOP_ERRORS
    if error.code
    not in {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.TARGET_NOT_AUTHORIZED,
        ipc_errors.DAEMON_ERROR,
    }
)


def _spec(
    name: str,
    params_schema: dict[str, Any],
    result_schema: dict[str, Any],
    errors: tuple[MethodError, ...],
) -> MethodSpec:
    return MethodSpec(
        name=name,
        owner="daemon.routine",
        params_schema=params_schema,
        result_schema=result_schema,
        errors=errors,
        mode="unary",
        mutates=True,
        retry="never",
        audience=("local-operator", "bound-agent"),
        http_exposed=False,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(mode="never", scope=name),
    )


ADD_SPEC = _spec(
    "routine.add",
    schemas.ADD_PARAMS,
    schemas.ADD_RESULT,
    BASE_ERRORS
    + _add_admission_errors()
    + (
        MethodError("ROUTINE_EXISTS"),
        MethodError("ROUTINE_COORDINATOR_IDENTITY_MISMATCH"),
        MethodError("ROUTINE_COORDINATOR_UNAVAILABLE"),
    )
    + COORDINATOR_ERRORS
    + ADD_LIFECYCLE_ERRORS,
)
REMOVE_SPEC = _spec(
    "routine.remove",
    schemas.REMOVE_PARAMS,
    schemas.REMOVE_RESULT,
    BASE_ERRORS
    + (
        MethodError(ipc_errors.ROUTINE_LAST_BINDING, schemas.LAST_BINDING_DATA),
        MethodError("ROUTINE_BUSY"),
        MethodError("PAC_GRAPH_NOT_OWNER"),
        MethodError("PAC_GRAPH_OVERLOADED"),
        MethodError("PAC_GRAPH_PENDING"),
    )
    + COORDINATOR_ERRORS
    + REMOVE_LIFECYCLE_ERRORS,
)
SET_SPEC = _spec(
    "routine.set",
    schemas.SET_PARAMS,
    schemas.SET_RESULT,
    BASE_ERRORS
    + ADMISSION_ERRORS
    + (
        MethodError("ROUTINE_BUSY"),
        MethodError(ipc_errors.ROUTINE_NAME_IMMUTABLE),
        MethodError(ipc_errors.ROUTINE_BINDING_IMMUTABLE),
    ),
)


def add(
    app: RoutineWorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    copied = dict(params)
    app.workflow_caller(copied)
    return app.routine_add(copied)


def _authorize_remove_or_set(
    app: RoutineWorkflowPort, params: Mapping[str, Any]
) -> None:
    caller = app.workflow_caller(params)
    if caller == canonical_user_uri(app.owner):
        return
    current = app.routine_service_status(params.get("name"))
    if current is None:
        return
    if not app.routine_caller_is(caller, current["owner"], current.get("actor")):
        raise DaemonRequestError(
            ipc_errors.CALLER_NOT_AUTHORIZED, "caller does not own this routine"
        )


def remove(
    app: RoutineWorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    copied = dict(params)
    _authorize_remove_or_set(app, copied)
    return app.routine_remove(copied)


def set_(
    app: RoutineWorkflowPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    del trusted_message_origin
    copied = dict(params)
    _authorize_remove_or_set(app, copied)
    return app.routine_set(copied)


BINDINGS = ((ADD_SPEC, add), (REMOVE_SPEC, remove), (SET_SPEC, set_))
