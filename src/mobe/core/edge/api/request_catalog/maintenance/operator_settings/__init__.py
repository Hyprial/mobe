"""``config.get``: read back every operator setting ``config set`` writes (#1452).

A local-operator read over IPC with no parameters, admitted like
``autoupdate.configure`` and not HTTP-exposed.  The application owns the
readers behind ``MaintenancePort.config_get``, so this handler imports no app
code; the
CLI's ``mobe config get [<key>]`` picks a key from this result and renders it.
``invalid`` names the keys whose stored file could not be read; their value
is ``null``.  The update scheduler supplies ``autoUpgrade`` and
``updateTrack``, so a daemon without it is not ready, like ``autoupdate.status``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import (
    IdempotencySpec, MethodError, MethodExample, MethodExampleError,
    MethodExampleSet, MethodSpec, ipc_errors,
)

from mobe.core.edge.api.ports import MaintenancePort
from ..update_settings import SETTINGS_FIELDS

_KEYS = (
    "autoUpgrade", "updateTrack", "forwarding.mode", "org.fetchSource",
    "dispatch.reminder", "modelBinding.operationLimit",
)
_SETTINGS = {
    "autoUpgrade": {"type": ["boolean", "null"]},
    "updateTrack": SETTINGS_FIELDS["track"],
    "forwarding.mode": {"type": ["string", "null"], "enum": ["off", "auto", "on", None]},
    "org.fetchSource": {"type": ["string", "null"], "enum": ["mesh", "orgfs", None]},
    "dispatch.reminder": {"type": ["string", "null"]},
    "modelBinding.operationLimit": {"type": ["integer", "null"], "minimum": 10000, "maximum": 2147483647},
}

SPEC = MethodSpec(
    name="config.get", owner="daemon.autoupdate",
    params_schema={"type": "object", "properties": {}, "additionalProperties": False},
    result_schema={
        "type": "object", "additionalProperties": False, "required": ["settings", "invalid"],
        "properties": {
            "settings": {
                "type": "object", "additionalProperties": False,
                "properties": _SETTINGS, "required": list(_KEYS),
            },
            "invalid": {"type": "array", "items": {"type": "string", "enum": list(_KEYS)}},
        },
    },
    errors=tuple(MethodError(code, description="No data payload.") for code in (
        ipc_errors.INVALID_ARGUMENT, ipc_errors.LOCAL_OPERATOR_REQUIRED, ipc_errors.DAEMON_ERROR,
        ipc_errors.DAEMON_RESTORING, ipc_errors.DAEMON_NOT_READY,
    )),
    mode="unary", mutates=False, retry="safe", audience=("local-operator",),
    http_exposed=False, confirmation="none",
    idempotency=IdempotencySpec(mode="safe", scope="operator-settings-read"),
)

_DEFAULTS = {
    "autoUpgrade": True, "updateTrack": "nightly", "forwarding.mode": "auto", "org.fetchSource": "mesh",
    "dispatch.reminder": (
        "Pick each PAC node's tier by its role: execution nodes on the fast tier (kimi / glm / deepseek); "
        "planning and design nodes on the strong tier (gpt / claude)."
    ),
    "modelBinding.operationLimit": 10000,
}

EXAMPLES = MethodExampleSet(
    method=SPEC.name,
    empty_not_applicable="Every settable key is always reported, with its default when unset.",
    cases=(
        MethodExample(name="defaults", kind="success", description="A script install with nothing set.",
                      params={}, result={"settings": _DEFAULTS, "invalid": []}),
        MethodExample(name="unreadable-settings", kind="success",
                      description="An unparseable settings.json marks only the keys stored in it.",
                      params={}, result={"settings": {
                          **_DEFAULTS, "autoUpgrade": None, "forwarding.mode": None,
                          "org.fetchSource": None, "modelBinding.operationLimit": None,
                      }, "invalid": ["autoUpgrade", "forwarding.mode", "org.fetchSource",
                                     "modelBinding.operationLimit"]}),
        MethodExample(name="with-params", kind="invalid-params", description="The read takes no parameters.",
                      params={"key": "autoUpgrade"},
                      error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "params must be an empty object")),
        MethodExample(name="unavailable", kind="domain-error", description="No update scheduler is installed.",
                      params={}, error=MethodExampleError(
                          ipc_errors.DAEMON_NOT_READY, "The update scheduler is not available.")),
        MethodExample(name="not-operator", kind="domain-error", description="Only a local operator over IPC reads it.",
                      params={}, error=MethodExampleError(
                          ipc_errors.LOCAL_OPERATOR_REQUIRED, "A local operator is required.")),
    ),
)


def read(
    app: MaintenancePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    return app.config_get()


BINDINGS = ((SPEC, read),)
