"""Closed request, result and classification shapes for model configuration.

Decision record (credential-method retirement, 2026-12-09; coordinator ruling)
- The binding coordinator and store refuse a binding-format mismatch with
  phase ``bind`` on configure, status and cancel, while request validation
  uses phase ``validate``; undeclared, the bind refusals became DAEMON_ERROR.
  The declaration widens MODEL_CONFIGURATION_INVALID to both phases instead
  of changing the product phase, because the same refuse functions serve the
  agent.start path, whose declaration was widened the same way.
"""

from mobe.error import codes
from mobe.kernel import MethodError

TEXT = {"type": "string", "minLength": 1, "maxLength": 512}
REVISION = {"type": "integer", "minimum": 0, "maximum": 9007199254740991}
POSITIVE = {**REVISION, "minimum": 1}
NULL_REVISION = {**REVISION, "type": ["integer", "null"]}


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


CONFIGURATION = obj({
    "model": TEXT,
    "harness": {"enum": ["pi", "claude", "codex", "jev"]},
    "mode": {"enum": ["headless", "interactive"]},
})
SAVED_CONFIGURATION = obj({
    "schemaVersion": {"const": 2}, **CONFIGURATION["properties"],
    "intentDigest": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
})
TARGET = {"name": TEXT, "member": TEXT, "operationId": TEXT}
CONFIGURE_PARAMS = obj({**TARGET, "expectedBindingRevision": REVISION,
    "expectedCellRevision": POSITIVE, "configuration": CONFIGURATION},
    ["name", "operationId", "expectedBindingRevision", "expectedCellRevision", "configuration"])
CANCEL_PARAMS = obj({**TARGET, "expectedBindingRevision": REVISION},
                    ["name", "operationId", "expectedBindingRevision"])
STATUS_PARAMS = obj(TARGET, ["name"])
OPERATION = obj({
    "operationId": TEXT, "phase": {"enum": ["prepared", "finalized", "cancelled"]},
    "requestDigest": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
    "expectedBindingRevision": REVISION, "resultBindingRevision": NULL_REVISION,
    "coordinationPhase": {"enum": [None, "planned", "applied", "cancelling", "compensated"]},
    "expectedCellRevision": NULL_REVISION, "observedCellRevision": NULL_REVISION,
})
RESULT = obj({
    "ok": {"const": True}, "agentId": TEXT, "member": TEXT,
    "binding": {"anyOf": [{"type": "null"}, obj({"bindingRef": TEXT,
        "bindingRevision": POSITIVE, "configuration": SAVED_CONFIGURATION})]},
    "operation": {"anyOf": [{"type": "null"}, OPERATION]},
    "cell": obj({"cellId": TEXT, "revision": NULL_REVISION,
                 "intentMatches": {"type": ["boolean", "null"]}}),
    "cleanupPending": {"type": "boolean"}, "runtime": {"const": "not-verified"},
})
ERRORS = tuple(MethodError(code) for code in (
    codes.INVALID_ARGUMENT, codes.CALLER_NOT_AUTHORIZED, codes.TARGET_NOT_AUTHORIZED,
    codes.AGENT_NOT_FOUND, codes.USER_AGENT_IMMUTABLE, codes.ORG_SOURCE_UNREACHABLE,
    codes.DAEMON_ERROR,
)) + tuple(MethodError(code, obj({"phase": {"const": phase} if isinstance(phase, str) else {"enum": phase},
                         "reason": {"enum": reasons}, **({"gatewayStatus": {"type": "integer", "minimum": 100, "maximum": 599}}
                         if code == codes.SERVICE_UNAVAILABLE else {})}, ["phase", "reason"]))
    for code, phase, reasons in (
        (codes.MODEL_CONFIGURATION_INVALID, ["validate", "bind"], ["invalid-selection", "binding-format", "operation-limit-setting"]),
        (codes.MODEL_CONFIGURATION_CONFLICT, "bind", ["revision-mismatch", "cell-revision-mismatch",
            "cell-intent-mismatch", "operation-digest-mismatch", "operation-already-completed",
            "agent-incarnation-changed"]),
        (codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", ["state-unreadable", "destroy-cleanup-pending",
            "operation-in-progress", "cell-outcome-unknown", "coordination-unavailable"]),
        (codes.MODEL_AUTH_UNAVAILABLE, "authorize", ["missing", "revoked", "unreadable", "ambiguous"]),
        (codes.SERVICE_UNAVAILABLE, "validate", ["gateway-unavailable", "gateway-refused"]),
        (codes.TARGET_NOT_FOUND, "validate", ["model-not-found"]),
        (codes.MODEL_COMBINATION_UNSUPPORTED, "admission", ["runtime-option", "mode", "harness"]),
        (codes.MODEL_OPERATION_CAPACITY_EXCEEDED, "bind", ["operation-capacity"]),
    ))
