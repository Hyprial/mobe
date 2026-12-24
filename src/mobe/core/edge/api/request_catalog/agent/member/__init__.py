"""Only an authenticated member relay can invoke the four report methods."""

from functools import partial

from mobe.core.runtime.harness import MemberCarrierReports
from mobe.kernel import (
    DaemonRequestError,
    IdempotencySpec,
    MethodError,
    MethodSpec,
    ipc_errors,
)

from ...registry import BoundMethod, MethodRegistry


_TEXT = {"type": "string", "minLength": 1, "maxLength": 128}
_INT = {"type": "integer", "minimum": 0}
_BOOL = {"type": "boolean"}
_CONFIRM = {"ok": {"const": True}}
_IDENTITY = {
    "actor": {"type": "string", "minLength": 1},
    "member": _TEXT,
    "sessionRef": _TEXT,
    "producerEpoch": _TEXT,
}
_CAPABILITIES = {
    "type": "object",
    "properties": {
        "wholeSessionTurns": _BOOL,
        "preparation": _BOOL,
        "permissionWait": _BOOL,
        "producerActivity": _BOOL,
    },
    "required": ["wholeSessionTurns", "preparation", "permissionWait", "producerActivity"],
    "additionalProperties": False,
}
_OPEN_RUN = {
    "type": "object",
    "properties": {
        "reportId": _TEXT,
        "phase": {"type": "string", "enum": ["prepared", "executing"]},
        "elapsedMs": {"type": "integer", "minimum": 0, "maximum": 604800000},
    },
    "required": ["reportId", "phase"],
    "additionalProperties": False,
}
_REFRESH = {
    "daemonEpoch": _TEXT,
    "schemaVersion": {"type": "integer", "enum": [1]},
    "seq": _INT,
    "openRuns": {"type": "array", "maxItems": 64, "items": _OPEN_RUN},
    "capabilities": _CAPABILITIES,
}
_REFRESH_RESULT = {
    "type": "object",
    "properties": {
        "ok": {"const": True},
        "schemaVersion": {"type": "integer", "enum": [1]},
        "refreshedAtMs": _INT,
        "applied": _BOOL,
        "resyncCleared": _BOOL,
        "observationGapCleared": _BOOL,
        "rejectionReason": {
            "enum": [None, "retired_producer", "producer_history_exhausted",
                     "stale_sequence", "mount_unavailable", "stale_daemon_epoch"],
        },
    },
    "required": ["ok", "schemaVersion", "refreshedAtMs", "applied",
                 "resyncCleared", "observationGapCleared", "rejectionReason"],
    "additionalProperties": False,
}


def _object(fields, optional=()):
    return {
        "type": "object",
        "properties": fields,
        "required": [k for k in fields if k not in optional],
        "additionalProperties": False,
    }


def _admit(app, params, *, trusted_message_origin=None):
    if (
        not isinstance(app, MemberCarrierReports)
        or trusted_message_origin != "member-relay"
    ):
        raise DaemonRequestError(
            ipc_errors.CALLER_NOT_AUTHORIZED, "A bound member relay is required"
        )


def _handle(handler, app, params, *, trusted_message_origin=None):
    return handler(app, params)


def _binding(suffix, handler, fields, result, optional=(), *, extra_errors=()):
    method = "agent.member." + suffix
    spec = MethodSpec(
        name=method,
        owner="daemon.agents",
        params_schema=_object({**_IDENTITY, **fields}, optional),
        result_schema=result,
        errors=tuple(
            MethodError(code)
            for code in (
                ipc_errors.INVALID_ARGUMENT,
                ipc_errors.CALLER_NOT_AUTHORIZED,
                ipc_errors.STALE_SESSION,
                ipc_errors.SESSION_SUPERSEDED,
                *extra_errors,
            )
        ),
        mode="unary",
        mutates=False,
        retry="safe",
        audience=("bound-agent",),
        http_exposed=False,
        confirmation="none",
        idempotency=IdempotencySpec(mode="safe", scope="member-launch"),
    )
    return BoundMethod(spec, partial(_handle, handler), preauthorize=_admit)


HANDSHAKE = _binding(
    "carrier.hello",
    MemberCarrierReports.hello,
    {
        "channelBuildVersion": _TEXT,
        "channelProtocolVersion": _INT,
        "capabilities": _REFRESH["capabilities"],
    },
    _object({**_CONFIRM, "daemonEpoch": _TEXT, "ready": _BOOL, "refreshRequired": _BOOL}),
)
_BINDINGS = (
    HANDSHAKE,
    _binding(
        "turn.started",
        MemberCarrierReports.turn_started,
        {"daemonEpoch": _TEXT, "reportId": _TEXT, "deliveryId": _TEXT},
        _object({**_CONFIRM, "startedAtMs": _INT}),
        ("deliveryId",),
    ),
    _binding(
        "turn.ended",
        MemberCarrierReports.turn_ended,
        {
            "daemonEpoch": _TEXT,
            "reportIds": {
                "type": "array",
                "items": _TEXT,
                "minItems": 1,
                "maxItems": 1000,
            },
            "status": {"enum": ["completed", "failed"]},
            "deliveryId": _TEXT,
        },
        _object({**_CONFIRM, "endedAtMs": _INT, "turnCount": _INT}),
        ("status", "deliveryId"),
        extra_errors=(ipc_errors.INBOX_CONTENT_INVALID,),
    ),
    _binding(
        "turn.refresh",
        MemberCarrierReports.turn_refresh,
        _REFRESH,
        _REFRESH_RESULT,
    ),
)
REPORT_REGISTRY = MethodRegistry.from_bindings(_BINDINGS)
