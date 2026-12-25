"""IPC-only MethodSpecs for rebind and agent-home migration mutations."""

from mobe.identity import AgentError
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ..entity import UNEXPECTED_ERROR
from . import schemas


def _errors(*codes):
    return tuple(MethodError(code) for code in codes)


COMMON_ERRORS = (
    MethodError(ipc_errors.INVALID_ARGUMENT, schemas.INVALID_ARGUMENT_DATA),
    *_errors(
        ipc_errors.USER_AGENT_IMMUTABLE,
        ipc_errors.AGENT_NOT_FOUND,
        AgentError.code,
        ipc_errors.AGENT_MIGRATION_BUSY,
    ),
)


def _spec(name, params_schema, result_schema, errors, *, scope):
    return MethodSpec(
        name=name,
        owner="daemon.agent",
        params_schema=params_schema,
        result_schema=result_schema,
        errors=errors,
        mode="unary",
        mutates=True,
        retry="never",
        audience=("local-operator",),
        http_exposed=False,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(mode="never", scope=scope),
    )


REBIND_SPEC = _spec(
    "agent.config.rebind",
    schemas.REBIND_PARAMS,
    schemas.REBIND_RESULT,
    COMMON_ERRORS
    + (
        UNEXPECTED_ERROR,
        MethodError(ipc_errors.CALLER_NOT_AUTHORIZED),
        *_errors(
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_SOURCE,
            ipc_errors.AGENT_CONFIG_REBIND_INVALID_MAPPING,
            ipc_errors.AGENT_CONFIG_REBIND_SYMLINK,
            ipc_errors.AGENT_CONFIG_REBIND_OWNERSHIP,
            ipc_errors.AGENT_CONFIG_REBIND_MODE,
            ipc_errors.AGENT_CONFIG_REBIND_SECRET_CONTENT,
            ipc_errors.AGENT_CONFIG_REBIND_NO_BINDING,
            ipc_errors.AGENT_CONFIG_REBIND_SOURCE_DRIFT,
            ipc_errors.AGENT_CONFIG_REBIND_RECEIPT_INVALID,
            ipc_errors.AGENT_CONFIG_REBIND_TARGET_DRIFT,
            ipc_errors.AGENT_CONFIG_REBIND_CLEANUP_FAILED,
            ipc_errors.AGENT_CONFIG_CAS_MISMATCH,
            ipc_errors.AGENT_INCARNATION_MISMATCH,
        ),
        MethodError(
            ipc_errors.AGENT_CONFIG_REBIND_IN_PROGRESS,
            schemas.REBIND_IN_PROGRESS_DATA,
        ),
        MethodError(
            ipc_errors.AGENT_CONFIG_REBIND_NOT_QUIESCENT,
            schemas.REBIND_QUIESCENCE_DATA,
        ),
    ),
    scope="agent-config-rebind-write",
)
PREFLIGHT_SPEC = _spec(
    "agent.migrate.preflight",
    schemas.PREFLIGHT_PARAMS,
    schemas.PREFLIGHT_RESULT,
    COMMON_ERRORS,
    scope="agent-home-migration-preflight",
)
EXECUTE_SPEC = _spec(
    "agent.migrate.execute",
    schemas.EXECUTE_PARAMS,
    schemas.MIGRATION_RESULT,
    COMMON_ERRORS,
    scope="agent-home-migration-execute",
)
ROLLBACK_SPEC = _spec(
    "agent.migrate.rollback",
    schemas.ROLLBACK_PARAMS,
    schemas.MIGRATION_RESULT,
    COMMON_ERRORS,
    scope="agent-home-migration-rollback",
)

SPECS = (REBIND_SPEC, PREFLIGHT_SPEC, EXECUTE_SPEC, ROLLBACK_SPEC)
