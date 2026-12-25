"""IPC-only MethodSpecs for the eight legacy agent administration names."""

from mobe.identity import AgentError
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from . import schemas


def _errors(*codes):
    return tuple(MethodError(code) for code in codes)


def _spec(name, params_schema, result_schema, errors, *, mutates, scope):
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=name,
        owner="daemon.agent",
        params_schema=params_schema,
        result_schema=result_schema,
        errors=errors,
        mode="unary",
        mutates=mutates,
        retry=retry,
        audience=("local-operator",),
        http_exposed=False,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(mode=retry, scope=scope),
    )


GET_SPEC = _spec(
    "agent.get",
    schemas.GET_PARAMS,
    schemas.GET_RESULT,
    _errors(ipc_errors.INVALID_ARGUMENT, ipc_errors.AGENT_NOT_FOUND, AgentError.code),
    mutates=False,
    scope="agent-get-read",
)
READINESS_SPEC = _spec(
    "agent.readiness",
    schemas.READINESS_PARAMS,
    schemas.READINESS_RESULT,
    _errors(ipc_errors.INVALID_ARGUMENT, ipc_errors.AGENT_NOT_FOUND, AgentError.code),
    mutates=False,
    scope="agent-readiness-probe",
)
GRANT_SPEC = _spec(
    "agent.grant",
    schemas.GRANT_PARAMS,
    schemas.GRANT_RESULT,
    _errors(
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.USER_AGENT_IMMUTABLE,
        ipc_errors.AGENT_NOT_FOUND,
        AgentError.code,
        "STALE_AGENT_GRANT",
        ipc_errors.DOMAIN_COMMAND_TIMEOUT,
        ipc_errors.PORT_CLOSING,
        ipc_errors.PORT_OVERLOADED,
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
    ),
    mutates=True,
    scope="agent-capability-grant-write",
)
GRANTS_SPEC = _spec(
    "agent.grants",
    schemas.GRANTS_PARAMS,
    schemas.GRANTS_RESULT,
    _errors(ipc_errors.INVALID_ARGUMENT),
    mutates=False,
    scope="agent-capability-grants-read",
)
REVOKE_SPEC = _spec(
    "agent.revoke",
    schemas.REVOKE_PARAMS,
    schemas.REVOKE_RESULT,
    _errors(
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.AGENT_NOT_FOUND,
        AgentError.code,
        "STALE_AGENT_GRANT",
        ipc_errors.DOMAIN_COMMAND_TIMEOUT,
        ipc_errors.PORT_CLOSING,
        ipc_errors.PORT_OVERLOADED,
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
    ),
    mutates=True,
    scope="agent-capability-revoke-write",
)
UNBLOCK_SPEC = _spec(
    "agent.unblock",
    schemas.UNBLOCK_PARAMS,
    schemas.UNBLOCK_RESULT,
    _errors(
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.USER_AGENT_IMMUTABLE,
        ipc_errors.AGENT_NOT_FOUND,
        AgentError.code,
        ipc_errors.DOMAIN_COMMAND_TIMEOUT,
        ipc_errors.PORT_CLOSING,
        ipc_errors.PORT_OVERLOADED,
        ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
    ),
    mutates=True,
    scope="agent-unblock-write",
)
RESTORE_POLICY_SPEC = _spec(
    "agent.restore-policy",
    schemas.RESTORE_POLICY_PARAMS,
    schemas.RESTORE_POLICY_RESULT,
    _errors(ipc_errors.INVALID_ARGUMENT, ipc_errors.USER_AGENT_IMMUTABLE),
    mutates=True,
    scope="agent-restore-policy-write",
)
RESTORE_THRESHOLD_SPEC = _spec(
    "agent.restore-threshold",
    schemas.RESTORE_THRESHOLD_PARAMS,
    schemas.RESTORE_THRESHOLD_RESULT,
    _errors(ipc_errors.INVALID_ARGUMENT),
    mutates=True,
    scope="agent-restore-threshold-write",
)

SPECS = (
    GET_SPEC,
    READINESS_SPEC,
    GRANT_SPEC,
    GRANTS_SPEC,
    REVOKE_SPEC,
    UNBLOCK_SPEC,
    RESTORE_POLICY_SPEC,
    RESTORE_THRESHOLD_SPEC,
)
