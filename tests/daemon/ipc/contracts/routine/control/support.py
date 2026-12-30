"""Producer-shaped routine control inputs, results and recording bindings."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from mobe.core.edge.api.ipc.params import _required_string
from mobe.identity import PAC_PRINCIPAL_UNVERIFIED
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.application_port import FakeRoutineWorkflowPort

CONTROL_METHODS = ("routine.add", "routine.remove", "routine.set")
HANDLERS = {
    "routine.add": "routine_add",
    "routine.remove": "routine_remove",
    "routine.set": "routine_set",
}
PARAM_FIELDS = {
    "routine.add": {"actor", "sessionRef", "yaml", "operationId"},
    "routine.remove": {"actor", "sessionRef", "name", "operationId"},
    "routine.set": {"actor", "sessionRef", "name", "yaml"},
}
BASE_ERRORS = frozenset(
    {
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.ROUTINE_UNAVAILABLE,
        "ROUTINE_NOT_FOUND",
        "ROUTINE_OVERLOADED",
        "ROUTINE_CLOSING",
        "ROUTINE_COMMAND_TIMEOUT",
        "ROUTINE_PROTOCOL_ERROR",
        ipc_errors.CALLER_NOT_AUTHORIZED,
        PAC_PRINCIPAL_UNVERIFIED,
        ipc_errors.DAEMON_RESTORING,
        ipc_errors.DAEMON_ERROR,
    }
)
ADMISSION_ERRORS = frozenset(
    {
        ipc_errors.ROUTINE_SCHEMA_ERROR,
        ipc_errors.USER_AGENT_IMMUTABLE,
        ipc_errors.DISPATCH_ROLE_MISMATCH,
        ipc_errors.SENDER_UNRESOLVED,
        ipc_errors.AMBIGUOUS_TARGET,
        ipc_errors.TARGET_UNRESOLVED,
        ipc_errors.AGENT_ADDRESS_RETIRED,
        ipc_errors.INVALID_AGENT_NAME,
        "WORKFLOW_REMOTE_UNAVAILABLE",
        "WORKFLOW_REMOTE_INVALID",
        "WORKFLOW_NOT_OWNER",
        "WORKFLOW_REMOTE_ACTOR_NOT_FOUND",
    }
)
EXPECTED_ERRORS = {
    "routine.add": BASE_ERRORS
    | ADMISSION_ERRORS
    | {
        ipc_errors.MODEL_OPERATION_CAPACITY_EXCEEDED,
        ipc_errors.ORG_SOURCE_UNREACHABLE,
        "ROUTINE_EXISTS",
        "ROUTINE_COORDINATOR_CONFLICT",
        "ROUTINE_COORDINATOR_INVALID",
        "ROUTINE_COORDINATOR_IDENTITY_MISMATCH",
        "ROUTINE_COORDINATOR_UNAVAILABLE",
        "ROUTINE_OPERATION_CONFLICT",
        "ROUTINE_COORDINATOR_BUSY",
        "ROUTINE_COORDINATOR_FAILED",
    },
    "routine.remove": BASE_ERRORS
    | {
        "ROUTINE_LAST_BINDING",
        "ROUTINE_BUSY",
        "ROUTINE_COORDINATOR_CONFLICT",
        "ROUTINE_COORDINATOR_INVALID",
        "PAC_GRAPH_NOT_OWNER",
        "PAC_GRAPH_OVERLOADED",
        "PAC_GRAPH_PENDING",
        "ROUTINE_OPERATION_CONFLICT",
        "ROUTINE_COORDINATOR_BUSY",
        "ROUTINE_COORDINATOR_FAILED",
    },
    "routine.set": BASE_ERRORS
    | ADMISSION_ERRORS
    | {
        "ROUTINE_BUSY",
        "ROUTINE_NAME_IMMUTABLE",
        "ROUTINE_BINDING_IMMUTABLE",
    },
}


def params_for(method: str) -> dict[str, Any]:
    values = {
        "routine.add": {
            "actor": "user:owner",
            "yaml": "version: 2\nname: duty\n",
            "operationId": "add-1",
        },
        "routine.remove": {
            "actor": "user:owner",
            "name": "duty",
            "operationId": "remove-1",
        },
        "routine.set": {
            "actor": "user:owner",
            "name": "duty",
            "yaml": "version: 2\nname: duty\n",
        },
    }
    return deepcopy(values[method])


def result_for(method: str) -> dict[str, Any]:
    values = {
        "routine.add": {
            "name": "duty",
            "enabled": True,
            "intervalSeconds": 900.0,
            "nextDueMs": 1_900_000,
        },
        "routine.remove": {"name": "duty", "removed": True},
        "routine.set": {"name": "duty", "enabled": True},
    }
    return deepcopy(values[method])


class ProxyApp(FakeRoutineWorkflowPort):
    def __init__(
        self,
        *,
        result: Any = None,
        error: BaseException | None = None,
        caller: str = "user:owner",
        caller_error: BaseException | None = None,
        current: dict[str, Any] | None = None,
        allowed: bool = True,
        service_present: bool = True,
        status_error: BaseException | None = None,
    ) -> None:
        self.owner = "owner"
        self.result = result
        self.error = error
        self.caller = caller
        self.caller_error = caller_error
        self.current = current or {
            "owner": "user:owner",
            "actor": "agent:owner:node:duty",
        }
        self.allowed = allowed
        self.service_present = service_present
        self.status_error = status_error
        self.events: list[tuple[Any, ...]] = []

    @property
    def calls(self) -> list[tuple[str, dict[str, Any]]]:
        return [event for event in self.events if event[0] in CONTROL_METHODS]

    def routine_service_status(self, name: object) -> dict[str, Any] | None:
        if not self.service_present:
            return None
        checked = _required_string(name, "name")
        self.events.append(("status", checked))
        if self.status_error is not None:
            raise self.status_error
        return deepcopy(self.current)

    def workflow_caller(self, params: Mapping[str, Any]) -> str:
        self.events.append(("caller", params))
        if self.caller_error is not None:
            raise self.caller_error
        return self.caller

    def routine_caller_is(self, caller: str, *principals: object) -> bool:
        self.events.append(("caller_is", caller, *principals))
        return self.allowed

    def _answer(self, method: str, params: Mapping[str, Any]) -> Any:
        self.events.append((method, params))
        if self.error is not None:
            raise self.error
        return deepcopy(result_for(method) if self.result is None else self.result)

    def routine_add(self, params: Mapping[str, Any]) -> Any:
        return self._answer("routine.add", params)

    def routine_remove(self, params: Mapping[str, Any]) -> Any:
        return self._answer("routine.remove", params)

    def routine_set(self, params: Mapping[str, Any]) -> Any:
        return self._answer("routine.set", params)


def caller_error(code: str = ipc_errors.STALE_SESSION) -> DaemonRequestError:
    return DaemonRequestError(
        PAC_PRINCIPAL_UNVERIFIED,
        "workflow actor claim has no matching live daemon session",
        {"cause": code},
    )


__all__ = [
    "ADMISSION_ERRORS",
    "BASE_ERRORS",
    "CONTROL_METHODS",
    "EXPECTED_ERRORS",
    "HANDLERS",
    "PARAM_FIELDS",
    "ProxyApp",
    "caller_error",
    "params_for",
    "result_for",
]
