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
        ipc_errors.INVALID_ARGUMENT, ipc_errors.LOCAL_OPERATOR_REQUIRED, ipc_errors.DAEMON_RESTORING,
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


_CHECK_FIELDS = {
    "currentVersion": {"type": "string", "minLength": 1},
    "availableVersion": {"type": "string", "minLength": 1},
    "availableDecision": {"type": "string", "enum": ["current", "upgrade", "downgrade"]},
    "track": _TRACK,
}

CHECK_SPEC = MethodSpec(
    name="autoupdate.check", owner="daemon.autoupdate",
    params_schema={"type": "object", "properties": {}, "additionalProperties": False},
    result_schema={
        "type": "object", "additionalProperties": False,
        "properties": _CHECK_FIELDS, "required": list(_CHECK_FIELDS),
    },
    errors=tuple(MethodError(code) for code in (
        ipc_errors.INVALID_ARGUMENT, ipc_errors.LOCAL_OPERATOR_REQUIRED, ipc_errors.DAEMON_RESTORING,
        ipc_errors.UNSUPPORTED_CAPABILITY, ipc_errors.SERVICE_UNAVAILABLE,
        ipc_errors.DAEMON_ERROR, ipc_errors.DAEMON_NOT_READY,
    )),
    mode="unary", mutates=False, retry="safe", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")), confirmation="none",
    idempotency=IdempotencySpec(mode="safe", scope="autoupdate.check"),
)

CHECK_EXAMPLES = MethodExampleSet(
    method=CHECK_SPEC.name,
    empty_not_applicable="A matching installation and manifest always yield a version decision.",
    cases=(
        MethodExample(name="upgrade", kind="success", description="A newer version is available.",
                      params={}, result={"currentVersion": "0.5.5.3", "availableVersion": "0.5.8",
                                         "availableDecision": "upgrade", "track": "nightly"}),
        MethodExample(name="current", kind="success", description="The offered wheel is already installed.",
                      params={}, result={"currentVersion": "0.5.5.3", "availableVersion": "0.5.5.3",
                                         "availableDecision": "current", "track": "nightly"}),
        MethodExample(name="downgrade", kind="success", description="Keep the newer installed version.",
                      params={}, result={"currentVersion": "0.5.5.3", "availableVersion": "0.5.5.2",
                                         "availableDecision": "downgrade", "track": "nightly"}),
        MethodExample(name="override", kind="invalid-params", description="Only the installed track may be checked.",
                      params={"track": "stable"},
                      error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "Expected empty parameters.")),
        MethodExample(name="unavailable", kind="domain-error", description="The check could not be completed.",
                      params={}, error=MethodExampleError(ipc_errors.SERVICE_UNAVAILABLE, "Could not check for updates.")),
    ),
)


def check(
    app: MaintenancePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    if not app.autoupdate_ready:
        raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "The update scheduler is not available.")
    return app.autoupdate_check()


def admit(app, params, *, trusted_message_origin=None):
    del app, params
    ipc_errors.require_local_operator(trusted_message_origin, "A local operator is required.")


def configure(
    app: MaintenancePort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    if not app.autoupdate_ready:
        raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "The update scheduler is not available.")
    return app.autoupdate_configure(params)
