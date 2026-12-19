"""Declared upgrade methods: one runner and an explicit target mobe home."""

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

_RESULT = {
    "type": "object", "required": ["steps", "pending"],
    "properties": {
        "steps": {"type": "array", "items": {"type": "object"}},
        "pending": {"type": "array", "items": {"type": "string"}},
        "legacyArgvFiles": {"type": "array", "items": {"type": "string"}},
        "legacyProcesses": {"type": "array", "items": {"type": "object"}},
    }, "additionalProperties": False,
}
_REFUSED = {
    "type": "object", "required": ["ok", "code", "error"],
    "properties": {"ok": {"const": False}, "code": {"const": ipc_errors.INVALID_ARGUMENT},
                   "error": {"type": "string"}}, "additionalProperties": False,
}


def _spec(name, mutates):
    return MethodSpec(name=name, owner="daemon.upgrade",
        params_schema={"type": "object", "properties": {"apply": {"type": "boolean"}} if mutates else {},
                       "additionalProperties": False},
        result_schema={"type": "object", "properties": {**_RESULT["properties"], **_REFUSED["properties"]},
                       "additionalProperties": False, "oneOf": [_RESULT, _REFUSED]} if mutates else _RESULT,
        errors=(MethodError(ipc_errors.INVALID_ARGUMENT), MethodError(ipc_errors.DAEMON_NOT_READY)),
        mode="unary", mutates=mutates, retry="never" if mutates else "safe",
        audience=("local-operator",), http_exposed=False, confirmation="none",
        idempotency=IdempotencySpec(mode="never" if mutates else "safe", scope=name))


def status(app, params, *, trusted_message_origin=None):
    return app._ipc_upgrade_steps_status()


def run(app, params, *, trusted_message_origin=None):
    if not params.get("apply", True):
        return {"ok": False, "code": ipc_errors.INVALID_ARGUMENT, "error": "apply required"}
    from mobe.core.domain.cells.kinds.org.network.request.operations import run_membership_migration as migrate
    return app._ipc_upgrade_steps_run(membership_migration=lambda: migrate(app))


UPGRADE_BINDINGS = ((_spec("upgrade.steps.run", True), run),)
