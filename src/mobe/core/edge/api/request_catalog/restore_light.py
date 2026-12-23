# Decision record:
# - Exact IPC-only declarations and named callbacks for the restore-light
#   lifecycle methods (ping and shutdown), kept in their own catalog module
#   rather than under maintenance/ so directory file limits stay intact.
# - Both declarations keep http_exposed=False, http_binding=None, and
#   ipc_param_validation="handler" so legacy open object parameters and
#   handler-owned validation order stay unchanged on the local IPC wire.
# - Serving ping is a readiness probe that forwards diagnostics from other
#   producers: top-level keys, common bootstrap keys, phase variants, and
#   zenoh's endpoint arrays and isolated flag stay closed and typed, while
#   evolving diagnostic subprojections (storageHealth, zenoh.session,
#   zenoh.isolation, forwarding) remain open JSON objects.
# - Only catalog probes opt in to the same in-memory readiness inputs as
#   daemon.catalog. Ordinary ping callers keep their existing response shape.
# - shutdown result_schema matches the identical 6-key acknowledgement emitted
#   by serving request_daemon_shutdown and the bootstrap wire host.
# - Callbacks use unique names (_handle_ping, _handle_shutdown) for static
#   reachability scanning.
"""IPC-only MethodSpec declarations and handlers for ping and shutdown."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ..ports import DaemonPort
from .daemon.readiness import READINESS_PROBES

JsonObject = dict[str, Any]
_READINESS_KEYS = ("onboarding", *sorted(READINESS_PROBES))

_JSON_VALUE: JsonObject = {
    "type": ["string", "number", "boolean", "null", "array", "object"],
}
_JSON_OBJECT: JsonObject = {
    "type": "object",
    "properties": {},
    "additionalProperties": _JSON_VALUE,
}
_NON_EMPTY_STRING: JsonObject = {"type": "string", "minLength": 1}
_NULLABLE_STRING: JsonObject = {"type": ["string", "null"]}
_POS_INT: JsonObject = {"type": "integer", "minimum": 1}
_STRING_ARRAY: JsonObject = {"type": "array", "items": {"type": "string"}}

_PING_PARAMS: JsonObject = {
    "type": "object",
    "properties": {},
    "additionalProperties": _JSON_VALUE,
}

_SHUTDOWN_PARAMS: JsonObject = {
    "type": "object",
    "properties": {"expectedEpoch": _NON_EMPTY_STRING},
    "additionalProperties": _JSON_VALUE,
}

_ZENOH: JsonObject = {
    "type": "object",
    "properties": {
        "listen": _STRING_ARRAY,
        "connect": _STRING_ARRAY,
        "session": _JSON_OBJECT,
        "isolated": {"type": "boolean"},
        "isolation": _JSON_OBJECT,
    },
    "required": ["listen", "connect", "session", "isolated", "isolation"],
    "additionalProperties": False,
}

_PING_RESULT: JsonObject = {
    "type": "object",
    "properties": {
        "running": {"const": True},
        "pid": _POS_INT,
        "epoch": _NON_EMPTY_STRING,
        "version": _NON_EMPTY_STRING,
        "nodeId": _NON_EMPTY_STRING,
        "owner": _NULLABLE_STRING,
        "socket": _NON_EMPTY_STRING,
        "phase": {
            "type": "string",
            "enum": ["bootstrap", "restoring", "serving", "reconciled"],
        },
        "restorePending": {"type": "boolean"},
        "catalogReadiness": {
            "type": "object",
            "properties": {key: {"type": "boolean"} for key in _READINESS_KEYS},
            "required": list(_READINESS_KEYS),
            "additionalProperties": False,
        },
        "identityMode": _NULLABLE_STRING,
        "identityIssuer": _NULLABLE_STRING,
        "storageHealth": _JSON_OBJECT,
        "zenoh": _ZENOH,
        "forwarding": _JSON_OBJECT,
    },
    "required": [
        "running",
        "pid",
        "epoch",
        "version",
        "nodeId",
        "owner",
        "socket",
        "phase",
        "restorePending",
    ],
    "additionalProperties": False,
}

_SHUTDOWN_RESULT: JsonObject = {
    "type": "object",
    "properties": {
        "ok": {"const": True},
        "stopping": {"const": True},
        "pid": _POS_INT,
        "epoch": _NON_EMPTY_STRING,
        "stateDir": _NON_EMPTY_STRING,
        "lockPath": _NON_EMPTY_STRING,
    },
    "required": ["ok", "stopping", "pid", "epoch", "stateDir", "lockPath"],
    "additionalProperties": False,
}

PING_SPEC = MethodSpec(
    name="ping",
    owner="daemon.lifecycle",
    params_schema=_PING_PARAMS,
    result_schema=_PING_RESULT,
    errors=(
        MethodError(ipc_errors.INVALID_ARGUMENT),
        MethodError(ipc_errors.DAEMON_ERROR),
    ),
    mode="unary",
    mutates=False,
    retry="safe",
    audience=("local-operator",),
    http_exposed=False,
    http_binding=None,
    confirmation="none",
    ipc_param_validation="handler",
    idempotency=IdempotencySpec(mode="safe", scope="daemon-ping"),
)

SHUTDOWN_SPEC = MethodSpec(
    name="shutdown",
    owner="daemon.lifecycle",
    params_schema=_SHUTDOWN_PARAMS,
    result_schema=_SHUTDOWN_RESULT,
    errors=(
        MethodError(ipc_errors.INVALID_ARGUMENT),
        MethodError("DAEMON_EPOCH_MISMATCH"),
        MethodError(ipc_errors.DAEMON_ERROR),
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=False,
    http_binding=None,
    confirmation="none",
    ipc_param_validation="handler",
    idempotency=IdempotencySpec(mode="never", scope="daemon-shutdown"),
)

RESTORE_LIGHT_SPECS = (PING_SPEC, SHUTDOWN_SPEC)


def _handle_ping(
    app: DaemonPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    """Keep optional runtime diagnostics out of per-request catalog checks."""

    del trusted_message_origin
    if params.get("catalogReadiness") is not True:
        return app.read_daemon_ping()
    return {**app.read_daemon_ping(catalog_only=True), "catalogReadiness": catalog_readiness(app)}


def catalog_readiness(app: DaemonPort) -> dict[str, bool]:
    """The readiness a catalog ping reports; the subscription hub compares it after a push."""

    return {
        "onboarding": app.has_onboarding_host,
        **{name: probe(app) for name, probe in READINESS_PROBES.items()},
    }


def _handle_shutdown(
    app: DaemonPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    """Delegate shutdown with a shallow dict copy of the caller parameters."""

    del trusted_message_origin
    return app.request_daemon_shutdown(dict(params))


RESTORE_LIGHT_BINDINGS = (
    (PING_SPEC, _handle_ping),
    (SHUTDOWN_SPEC, _handle_shutdown),
)

__all__ = [
    "PING_SPEC",
    "RESTORE_LIGHT_BINDINGS",
    "RESTORE_LIGHT_SPECS",
    "SHUTDOWN_SPEC",
    "_handle_ping",
    "_handle_shutdown",
]
