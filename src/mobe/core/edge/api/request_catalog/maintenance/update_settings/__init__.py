"""Local update preferences, independent of the IPC-only upgrade trigger."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import MaintenancePort
from mobe.kernel import (
    DaemonRequestError, HttpBinding, IdentityBinding, IdempotencySpec, MethodError,
    MethodExample, MethodExampleError, MethodExampleSet, MethodSpec, ipc_errors,
)

_TRACKS = ["stable", "nightly", "internal"]
_TRACK = {"type": "string", "enum": _TRACKS}
SETTINGS_FIELDS = {
    "installKind": {"type": "string", "enum": ["script", "developer-local", "developer-index", "developer-vcs"]},
    "track": {"type": ["string", "null"], "enum": [*_TRACKS, None]},
    "supportedTracks": {"type": "array", "items": _TRACK},
    "autoUpgradeEnabled": {"type": "boolean"},
}
SCRIPT_SETTINGS = {
    "installKind": "script", "track": "nightly", "supportedTracks": _TRACKS, "autoUpgradeEnabled": True,
}

SPEC = MethodSpec(
    name="autoupdate.configure", owner="daemon.autoupdate",
    params_schema={
        "type": "object", "additionalProperties": False,
        "properties": {"enabled": {"type": "boolean"}, "track": _TRACK},
        "oneOf": [{"type": "object", "required": ["enabled"]}, {"type": "object", "required": ["track"]}],
    },
    result_schema={
        "type": "object", "additionalProperties": False,
        "properties": SETTINGS_FIELDS, "required": list(SETTINGS_FIELDS),
    },
    errors=tuple(MethodError(code) for code in (
        ipc_errors.INVALID_ARGUMENT, ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.DAEMON_RESTORING,
        ipc_errors.UNSUPPORTED_CAPABILITY, ipc_errors.SERVICE_UNAVAILABLE, ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        ipc_errors.DAEMON_ERROR, ipc_errors.DAEMON_NOT_READY,
    )),
    mode="unary", mutates=True, retry="never", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")), confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="autoupdate.configure"),
)

EXAMPLES = MethodExampleSet(
    method=SPEC.name,
    empty_not_applicable="A confirmed write returns the effective update settings.",
    cases=(
        MethodExample(name="disabled", kind="success", description="Disable scheduled upgrades for this home.",
                      params={"enabled": False}, result={**SCRIPT_SETTINGS, "autoUpgradeEnabled": False}),
        MethodExample(name="stable", kind="success", description="Use stable on the next upgrade.",
                      params={"track": "stable"}, result={**SCRIPT_SETTINGS, "track": "stable"}),
        MethodExample(name="combined", kind="invalid-params", description="Only one setting per request.",
                      params={"enabled": True, "track": "stable"},
                      error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "Specify one setting.")),
        MethodExample(name="developer", kind="domain-error", description="Developer installs are managed manually.",
                      params={"enabled": True},
                      error=MethodExampleError(ipc_errors.UNSUPPORTED_CAPABILITY, "Script install required.")),
    ),
)


def admit(app, params, *, trusted_message_origin=None):
    check = getattr(app, "_is_local_operator", None)
    try:
        admitted = trusted_message_origin == "ipc" and callable(check) and check(params, trusted_message_origin)
    except Exception:
        admitted = False
    if not admitted:
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "A local operator is required.")


def configure(
    app: MaintenancePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    if not app.autoupdate_ready:
        raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "The update scheduler is not available.")
    return app.autoupdate_configure(params)
