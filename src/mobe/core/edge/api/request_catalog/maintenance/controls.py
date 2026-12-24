"""IPC-only maintenance control declarations and callbacks for B6a.

Decision record (B6a maintenance controls draft, 2026-12-12)
- ``autoupdate.trigger`` and ``down`` stay IPC-only (``http_exposed=False``,
  ``http_binding=None``), preserving the HTTP inventory and leaving
  ``MAINTENANCE_BINDINGS`` strictly read-only.
- Both callbacks delegate directly to the existing producers
  (``app.autoupdate_trigger`` and ``app.lifecycle_down``) without changing
  production behavior.  In particular, ``autoupdate.trigger`` does not insert
  a ``DAEMON_NOT_READY`` guard when ``_autoupdate`` is missing or ``None``:
  pre-migration ``autoupdate_trigger()`` raises ``AttributeError``, which
  ``_IpcServerMixin._response`` serializes as ``DAEMON_ERROR`` with no
  ``data`` payload; changing that wire error code to ``DAEMON_NOT_READY``
  requires an explicit owner decision.
- ``down`` keeps ``keep_intent`` strictly a Python-only keyword argument on
  ``app.lifecycle_down``: ``keep_intent`` / ``keepIntent`` are never declared as
  wire parameters and ``down(...)`` never forwards ``keep_intent``.
- Result schemas and error declarations reuse the existing maintenance status
  fields (``read_specs._RESULT``) and lifecycle stop schemas/errors
  (``agent.lifecycle._STOP_RESULT`` and ``_STOP_ERRORS`` minus unreachable
  caller/target authorization codes, plus ``DAEMON_RESTORING``).
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from mobe.core.edge.api.ports import AgentPort, MaintenancePort
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ..agent.lifecycle import _STOP_ERRORS, _STOP_RESULT
from .read_specs import _JSON_VALUE, _RESULT as _AUTOUPDATE_STATUS_RESULT

AUTOUPDATE_TRIGGER = "autoupdate.trigger"
DOWN = "down"
CONTROL_METHODS = frozenset({AUTOUPDATE_TRIGGER, DOWN})

_ACCEPTED_REASON = "accepted by daemon scheduler"
_REJECTED_REASON = "an update is already active or pending"

_SCHEDULER_REQUIRED_KEYS = (
    "running",
    "active",
    "pending",
    "nextRunAt",
    "retryAt",
    "lastTriggeredAt",
    "lastTrigger",
    "lastExitCode",
    "autoUpgradeEnabled",
    "lastSkipReason",
    "lastRun",
)
_SCHEDULER_OPTIONAL_KEYS = ("lastError",)

_SCHEDULER_STATUS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        key: deepcopy(_AUTOUPDATE_STATUS_RESULT["properties"][key])
        for key in (*_SCHEDULER_REQUIRED_KEYS, *_SCHEDULER_OPTIONAL_KEYS)
    },
    "required": list(_SCHEDULER_REQUIRED_KEYS),
    "additionalProperties": False,
}

_AUTOUPDATE_TRIGGER_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": deepcopy(_JSON_VALUE),
}

_AUTOUPDATE_TRIGGER_RESULT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"const": True},
        "triggered": {"type": "boolean"},
        "reason": {
            "type": "string",
            "enum": [_ACCEPTED_REASON, _REJECTED_REASON],
        },
        "scheduler": _SCHEDULER_STATUS_SCHEMA,
    },
    "required": ["ok", "triggered", "reason", "scheduler"],
    "additionalProperties": False,
}

_AUTOUPDATE_TRIGGER_ERRORS: tuple[MethodError, ...] = tuple(
    MethodError(code, description="No data payload.")
    for code in (
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.DAEMON_RESTORING,
        ipc_errors.DAEMON_ERROR,
    )
)

_LEGACY_PARAM_VALUE: dict[str, Any] = {
    "type": ["string", "number", "boolean", "null", "array", "object"],
    "description": (
        "Legacy value domain: the existing handler owns exact truthiness, "
        "requiredness and check order."
    ),
}

_DOWN_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "all": {
            **_LEGACY_PARAM_VALUE,
            "description": (
                "Only exact boolean True stops every desired adapter and harness."
            ),
        },
        "agentsOnly": {
            **_LEGACY_PARAM_VALUE,
            "description": "Only exact boolean True skips adapter shutdown.",
        },
        "target": {
            **_LEGACY_PARAM_VALUE,
            "description": (
                "Required non-empty string when all is not True: agent name, "
                "URI, id, qualified name, or adapter selector."
            ),
        },
        "provider": {
            **_LEGACY_PARAM_VALUE,
            "description": "Optional harness or adapter kind filter.",
        },
    },
    "additionalProperties": deepcopy(_JSON_VALUE),
}

_DOWN_RESULT: dict[str, Any] = deepcopy(_STOP_RESULT)
_DOWN_RESULT["properties"]["removed"]["description"] = "The deactivated harness or adapter rows."

_DOWN_EXCLUDED_STOP_CODES = frozenset(
    {
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.TARGET_NOT_AUTHORIZED,
    }
)

_DOWN_ERRORS: tuple[MethodError, ...] = tuple(
    error for error in _STOP_ERRORS if error.code not in _DOWN_EXCLUDED_STOP_CODES
) + (
    MethodError(
        ipc_errors.DAEMON_RESTORING,
        description="No data: the IPC restore gate refused dispatch.",
    ),
)

AUTOUPDATE_TRIGGER_SPEC = MethodSpec(
    name=AUTOUPDATE_TRIGGER,
    owner="daemon.autoupdate",
    params_schema=_AUTOUPDATE_TRIGGER_PARAMS,
    result_schema=_AUTOUPDATE_TRIGGER_RESULT,
    errors=_AUTOUPDATE_TRIGGER_ERRORS,
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=False,
    http_binding=None,
    confirmation="none",
    ipc_param_validation="handler",
    idempotency=IdempotencySpec(mode="never", scope=AUTOUPDATE_TRIGGER),
)

DOWN_SPEC = MethodSpec(
    name=DOWN,
    owner="daemon.agent.lifecycle",
    params_schema=_DOWN_PARAMS,
    result_schema=_DOWN_RESULT,
    errors=_DOWN_ERRORS,
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=False,
    http_binding=None,
    confirmation="none",
    ipc_param_validation="handler",
    idempotency=IdempotencySpec(mode="never", scope=DOWN),
)


def _handle_autoupdate_trigger(
    app: MaintenancePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    """Delegate ``autoupdate.trigger`` to the existing daemon producer."""

    del params, trusted_message_origin
    return app.autoupdate_trigger()


def _handle_down(
    app: AgentPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    """Delegate ``down`` to ``lifecycle_down`` without exposing ``keep_intent``."""

    del trusted_message_origin
    return app.lifecycle_down(dict(params))


BINDINGS = (
    (AUTOUPDATE_TRIGGER_SPEC, _handle_autoupdate_trigger),
    (DOWN_SPEC, _handle_down),
)

__all__ = [
    "AUTOUPDATE_TRIGGER",
    "AUTOUPDATE_TRIGGER_SPEC",
    "BINDINGS",
    "CONTROL_METHODS",
    "DOWN",
    "DOWN_SPEC",
]
