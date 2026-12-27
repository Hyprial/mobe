"""Closed request, result and classification shapes for model configuration."""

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
    "authKind": {"const": "connection"}, "model": TEXT,
    "harness": {"enum": ["pi", "claude", "codex"]},
    "mode": {"enum": ["headless", "interactive"]},
    "connectionRef": TEXT, "configRevision": POSITIVE,
})
SAVED_CONFIGURATION = obj({
    **CONFIGURATION["properties"],
    "intentDigest": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
})
JEV_SELECTION = obj({"harness": {"const": "jev"}, "mode": {"const": "headless"}, "model": TEXT})
LOGICAL_SELECTION = obj({key: CONFIGURATION["properties"][key] for key in ("harness", "mode", "model")})


def saved_selection(selection):
    return obj({**selection["properties"], "schemaVersion": {"const": 2},
                "intentDigest": SAVED_CONFIGURATION["properties"]["intentDigest"]})


TARGET = {"name": TEXT, "member": TEXT, "operationId": TEXT}
CONFIGURE_PARAMS = obj({**TARGET, "expectedBindingRevision": REVISION,
    "expectedCellRevision": POSITIVE, "configuration": {"oneOf": [CONFIGURATION, JEV_SELECTION, LOGICAL_SELECTION]}},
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
        "bindingRevision": POSITIVE, "configuration": {"oneOf": [
            SAVED_CONFIGURATION, saved_selection(JEV_SELECTION), saved_selection(LOGICAL_SELECTION)]}})]},
    "operation": {"anyOf": [{"type": "null"}, OPERATION]},
    "cell": obj({"cellId": TEXT, "revision": NULL_REVISION,
                 "intentMatches": {"type": ["boolean", "null"]}}),
    "cleanupPending": {"type": "boolean"}, "runtime": {"const": "not-verified"},
})
ERRORS = tuple(MethodError(code) for code in (
    codes.INVALID_ARGUMENT, codes.CALLER_NOT_AUTHORIZED, codes.LOCAL_OPERATOR_REQUIRED, codes.TARGET_NOT_AUTHORIZED,
    codes.AGENT_NOT_FOUND, codes.USER_AGENT_IMMUTABLE, codes.ORG_SOURCE_UNREACHABLE,
    codes.DAEMON_ERROR,
)) + (MethodError(codes.MODEL_CONFIGURATION_INVALID, {**obj({"phase": TEXT, "reason": TEXT}), "oneOf": [
    obj({"phase": {"const": "validate"}, "reason": {"enum": ["invalid-connection", "invalid-selection", "operation-limit-setting"]}}),
    obj({"phase": {"const": "bind"}, "reason": {"const": "binding-format"}}),
]}),) + tuple(MethodError(code, obj({"phase": {"const": phase}, "reason": {"enum": reasons}}))
    for code, phase, reasons in (
        (codes.MODEL_CONFIGURATION_CONFLICT, "bind", ["revision-mismatch", "cell-revision-mismatch",
            "cell-intent-mismatch", "operation-digest-mismatch", "operation-already-completed",
            "agent-incarnation-changed"]),
        (codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", ["state-unreadable", "destroy-cleanup-pending",
            "operation-in-progress", "cell-outcome-unknown", "coordination-unavailable"]),
        (codes.MODEL_AUTH_UNAVAILABLE, "authorize", ["missing", "revoked", "unreadable", "ambiguous"]),
        (codes.MODEL_COMBINATION_UNSUPPORTED, "admission", ["runtime-option", "mode"]),
        (codes.MODEL_OPERATION_CAPACITY_EXCEEDED, "bind", ["operation-capacity"]),
    ))

MISSING_MODEL = MethodError(codes.TARGET_NOT_FOUND, obj({
    "phase": {"const": "validate"}, "reason": {"const": "model-not-found"},
    "problem": {"const": "no-models"},
}, ["phase", "reason"]))
UNREACHED = {"enum": [name for name in codes.MAGPIE_PROBLEMS if name != "no-models"]}
GATEWAY_ERROR = MethodError(codes.SERVICE_UNAVAILABLE, {**obj({"phase": TEXT, "reason": TEXT, "gatewayStatus": {"type": "integer"}, "problem": UNREACHED}, ["phase", "reason"]), "oneOf": [
    obj({"phase": {"const": "validate"}, "reason": {"const": "gateway-refused"},
         "gatewayStatus": {"type": "integer", "minimum": 100, "maximum": 599}}),
    obj({"phase": {"const": "validate"}, "reason": {"const": "gateway-unavailable"},
         "problem": UNREACHED}, ["phase", "reason"]),
]})
