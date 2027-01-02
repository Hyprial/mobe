"""Local operator requests for a member's supervised communication program."""

from collections.abc import Mapping
from functools import partial
from typing import Any

from mobe.core.edge.api.ports import AgentPort
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors


def _object(properties, *optional):
    return {"type": "object", "properties": properties,
            "required": [k for k in properties if k not in optional], "additionalProperties": False}


def _list(schema):
    return {"type": "array", "items": schema}


_TEXT = {"type": "string", "minLength": 1}
_REF = {**_TEXT, "maxLength": 256}
_NULLABLE = {"type": ["string", "null"]}
_VERSION = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_BOOL = {"type": "boolean"}
_TRUE = {"type": "boolean", "const": True}
_COUNT = {"type": "integer", "minimum": 0}
_ROUTE = {key: _REF for key in ("host", "subject", "context", "authorization")}
_OPERATION = {"operation": _REF, "version": _VERSION}

START_CONNECTOR = {
    "description": "Local IPC only. Confirm, resume, or replace a communication binding.",
    "oneOf": [
        _object({**_OPERATION, "approval": _DIGEST, "confirm": _TRUE, "oldStopped": _BOOL,
                 "signature": {**_TEXT, "minLength": 88, "maxLength": 88}}, "oldStopped"),
        _object({"resume": _TRUE, "version": _VERSION}),
        _object({**_OPERATION, "replace": _TRUE, "bindingRevision": {"type": "integer", "minimum": 1}}),
    ],
}

_RELEASE = _object({"publisher": _REF, "package": _REF, "version": _REF, "digest": _DIGEST})
_NUMBER = {"type": "integer", "minimum": 0, "maximum": 9007199254740991}
_SEQUENCE = {**_NUMBER, "minimum": 1}
_DECISION = {"type": "string", "enum": ["active", "revoked"]}
_ISSUER = {"issuer": _REF, "account": _REF, "device": _REF}
_STATEMENT = _object({
    "purpose": {"const": "mobe.external.installation.v1"}, "protocol": {"const": "mobe.external.v1"},
    "signer": _REF, "keyId": _REF, "host": _REF, "hostRelease": _RELEASE, "pluginRelease": _RELEASE,
    "publicKey": {"type": "string", "pattern": "^[A-Za-z0-9+/]{43}=$"}, **_ISSUER,
    "sequence": _SEQUENCE, "issuedAtMs": _NUMBER, "expiresAtMs": _NUMBER, "state": _DECISION,
})
_ASSIGNED = {"operation": {"type": "string", "pattern": "^[A-Za-z0-9_.-]{1,128}$"}, "version": _VERSION}
_RECEIPT = _object({
    "ok": _TRUE, "host": _REF, "fingerprint": _DIGEST, "sequence": _SEQUENCE,
    "expiresAtMs": _NUMBER, "state": _DECISION,
})
_ASSIGNMENT = _object({
    "ok": _TRUE, **_ISSUER, **_ASSIGNED, **_ROUTE, "owner": _REF, "member": _REF,
    "agent": _REF, "entity": _REF, "source": _TEXT, "fingerprint": _DIGEST,
})

_PARAMS = {
    "prepare": _object({
        "name": _TEXT, **_OPERATION,
        "host": _object({**_ROUTE, "execution": _REF, "protocol": _REF,
                         "capabilities": {**_list(_REF), "maxItems": 32}}),
    }, "version"),
    "status": _object({"name": _TEXT, "operation": _REF}, "operation"),
    "release": _object({"name": _TEXT, **_OPERATION}),
    "installation": _object({
        "statement": _STATEMENT, "signature": {"type": "string", "pattern": "^[A-Za-z0-9+/]{86}==$"},
    }),
    "assignment": _object({"name": _REF, **_ASSIGNED}),
}

_OFFER = _object({
    "ok": _TRUE, **_ROUTE, **_OPERATION, "account": _REF, "device": _REF, "agent": _NULLABLE,
    "member": _TEXT, "create": _BOOL, "legacy": _BOOL, "stopsMember": _BOOL,
    "orgs": _list(_object({"org": _TEXT, "spaceId": _TEXT, "listed": _BOOL})),
    "currentHarness": _NULLABLE, "attempts": _object({"accepted": _COUNT, "uncertain": _COUNT}),
    "scope": _list(_REF), "expiresIn": {"type": "integer", "const": 120},
    "approval": _DIGEST, "challenge": _TEXT, "fingerprint": _DIGEST,
})
_STATE = _object({
    "ok": _TRUE, **_OPERATION, "endpoint": _TEXT, "state": {"type": "string", "enum": [
        "unbound", "unknown", "offline", "online", "stopping", "stopped",
        "needs-recovery", "native", "revoked", "superseded",
    ]},
}, "operation", "version", "endpoint")


_PREFLIGHT_ERRORS = (
    MethodError(ipc_errors.TERMINAL_SOCKET_PATH_TOO_LONG, description="The terminal socket path exceeds the platform limit."),
    MethodError(ipc_errors.TERMINAL_HOST_UNAVAILABLE, description="The private terminal host is unavailable."),
    MethodError(ipc_errors.AGENT_EXISTS, description="The Agent name is reserved for deletion."),
)


_RESULTS = {"prepare": _OFFER, "status": _STATE, "release": _STATE, "installation": _RECEIPT, "assignment": _ASSIGNMENT}
_MEMBER_ERROR = MethodError(ipc_errors.USER_AGENT_IMMUTABLE, description="User Agents cannot be connected.")


def _spec(action):
    mutates = action not in {"status", "assignment"}
    scope = "agent-connector-installation" if action == "installation" else "agent-connector"
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=f"agent.connector.{action}", owner="daemon.agent.lifecycle",
        params_schema=_PARAMS[action], result_schema=_RESULTS[action],
        errors=(
            MethodError(ipc_errors.INVALID_ARGUMENT, description="The request shape was not recognized."),
            MethodError(ipc_errors.LOCAL_OPERATOR_REQUIRED, description="Requires a local operator over IPC."),
            MethodError(ipc_errors.CALLER_NOT_AUTHORIZED, description="No matching member or authorized route."),
            MethodError(ipc_errors.SERVICE_UNAVAILABLE, description="Verify the current state before continuing."),
            *((_MEMBER_ERROR,) if action in {"prepare", "status", "release"} else ()),
            *(_PREFLIGHT_ERRORS if action in {"prepare", "release"} else ()),
        ),
        mode="unary", mutates=mutates, retry=retry, audience=("local-operator",), http_exposed=False,
        confirmation="none", idempotency=IdempotencySpec(mode=retry, scope=scope),
    )


def admit(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    ipc_errors.require_local_operator(trusted_message_origin, "Communication setup requires local IPC.")


def admit_start(app: AgentPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    if "connector" in params or params.get("harness") == "external":
        admit(app, params, trusted_message_origin=trusted_message_origin)


def _handle(
    app: AgentPort, params: Mapping[str, Any], *, action: str, trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    admit(app, params, trusted_message_origin=trusted_message_origin)
    return app.agent_connector(action, dict(params))


BINDINGS = tuple((_spec(action), partial(_handle, action=action)) for action in _PARAMS)
