"""``agent.reset.preview`` / ``agent.reset``: return an Agent to no harness.

Decision ``d-main-agent-impl`` (2026-12-20, #1518): reset is the main
Agent's way back to an unconfigured state, because the main Agent refuses
deletion.  It is open to every ordinary Agent; the owner's user agent stays
refused with ``USER_AGENT_IMMUTABLE``.  The pair mirrors the destroy
confirmation: the preview lists what is cleared and kept and issues an
``operationId`` bound to the caller, transport session and Agent
incarnation; execute accepts only that ``operationId`` and refuses a changed
Agent with ``PREVIEW_STALE``.  After reset the Agent is in exactly the state
``agent.create`` without a harness produces.
"""

from mobe.identity import AgentError
from mobe.kernel import (
    HttpBinding, IdentityBinding, IdempotencySpec, MethodError, MethodSpec,
    PreviewSpec, ipc_errors,
)

STRING = {"type": "string", "minLength": 1}
CLEARED = ("customDeny", "customAllow", "harness", "modelBindings", "cwd", "launchSpecs",
           "harnessArgs", "preferredHarness", "provider", "model", "lastHarness", "lastSessionId",
           "runtimeCapabilities")
KEPT = ("address", "displayName", "avatar", "memory", "conversations", "groups", "adapters", "main")
CLEARED_LIST = {"type": "array", "items": {"enum": list(CLEARED)}}
KEPT_LIST = {"type": "array", "items": {"enum": list(KEPT)}}
STRINGS = {"type": "array", "items": STRING}
DISPLAY_NAME = {"type": ["string", "null"]}
ERROR_CODES = (
    ipc_errors.INVALID_ARGUMENT, ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.LOCAL_OPERATOR_REQUIRED,
    ipc_errors.AGENT_NOT_FOUND, AgentError.code, ipc_errors.DAEMON_ERROR,
    ipc_errors.PREVIEW_UNKNOWN, ipc_errors.PREVIEW_EXPIRED, ipc_errors.PREVIEW_STALE,
    ipc_errors.OPERATION_IN_PROGRESS, ipc_errors.RATE_LIMITED,
    ipc_errors.AGENT_LAUNCH_IN_PROGRESS, ipc_errors.AGENT_RUNTIME_CONTEXT_STALE,
    ipc_errors.DOMAIN_COMMAND_TIMEOUT, ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
    ipc_errors.LIFECYCLE_OPERATION_UNSETTLED,
)
REFUSAL_CODES = (ipc_errors.AGENT_HOME_ACCESS_FAILED, ipc_errors.ORG_SOURCE_UNREACHABLE)
ERRORS = (
    *(MethodError(code) for code in ERROR_CODES),
    MethodError(
        ipc_errors.USER_AGENT_IMMUTABLE,
        description="The named agent is the owner's user agent, which is never administered; no data payload.",
    ),
)
REFUSALS = (
    MethodError(
        ipc_errors.AGENT_HOME_ACCESS_FAILED,
        description="The Agent's private workspace failed its check; no setting was changed and the message states the reason; no data payload.",
    ),
    MethodError(
        ipc_errors.ORG_SOURCE_UNREACHABLE,
        description="The cell cannot be written because the organization source is unavailable; no setting was changed; no data payload.",
    ),
)
COMMON = {
    "owner": "daemon.agent",
    "audience": ("local-operator", "internal"), "http_exposed": True,
    "http_binding": HttpBinding(IdentityBinding("none")),
}

PREVIEW = MethodSpec(
    name="agent.reset.preview", **COMMON, errors=ERRORS,
    params_schema={"type": "object", "properties": {"name": STRING},
                   "required": ["name"], "additionalProperties": False},
    result_schema={"type": "object", "properties": {
        "ok": {"const": True}, "actor": STRING, "agent": STRING,
        "displayName": DISPLAY_NAME, "main": {"type": "boolean"},
        "operationId": STRING, "expiresAt": {"type": "integer", "minimum": 0},
        "summary": STRING, "running": {"type": "boolean"},
        "clears": CLEARED_LIST, "removedMembers": STRINGS, "keeps": KEPT_LIST,
    }, "required": ["ok", "actor", "agent", "displayName", "main", "operationId", "expiresAt",
                    "summary", "running", "clears", "removedMembers", "keeps"],
    "additionalProperties": False},
    mutates=False, retry="safe", confirmation="preview", preview=PreviewSpec(ttl_seconds=300),
    idempotency=IdempotencySpec(mode="safe", scope="agent-reset-preview"),
)

EXECUTE = MethodSpec(
    name="agent.reset", **COMMON, errors=(*ERRORS, *REFUSALS),
    params_schema={"type": "object", "properties": {"operationId": STRING},
                   "required": ["operationId"], "additionalProperties": False},
    result_schema={"type": "object", "properties": {
        "ok": {"const": True}, "reset": {"const": True},
        "actor": STRING, "agent": STRING, "displayName": DISPLAY_NAME, "main": {"type": "boolean"},
        "stopped": STRINGS, "cleared": CLEARED_LIST, "removedMembers": STRINGS, "kept": KEPT_LIST,
    }, "required": ["ok", "reset", "actor", "agent", "displayName", "main", "stopped", "cleared",
                    "removedMembers", "kept"],
    "additionalProperties": False},
    mutates=True, retry="never", confirmation="execute", preview_of=PREVIEW.name,
    idempotency=IdempotencySpec(mode="never", scope="agent-reset-confirmation"),
)
