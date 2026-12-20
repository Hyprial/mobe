"""Bind platform removal to the existing operator confirmation protocol."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.ports import AdapterPort, AdapterRemoval
from mobe.kernel import DaemonRequestError, ipc_errors
from ...preview import confirmation_caller
from .specs import PREVIEW, EXECUTE, ERROR_CODES


def _failure(service: AdapterRemoval, error: BaseException) -> DaemonRequestError:
    code = service.error_code(error)
    if code not in ERROR_CODES:
        code = ipc_errors.DAEMON_ERROR
    return DaemonRequestError(code, "Platform deletion is not confirmed; inspect before a new preview")


def preview(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    caller, session = confirmation_caller(app, params, trusted_message_origin)
    service = app.adapter_removal_service()
    try:
        snapshot = service.observe(params["name"])
        summary = "Remove this local platform configuration. The remote app, the Agent and its cell binding remain."
        record = app.adapter_remove_previews.issue(PREVIEW, {"name": snapshot.name},
            caller=caller, session=session, summary=summary, resource_version=snapshot.digest)
        return {"ok": True, "name": snapshot.name, "provider": "lark",
                "operationId": record.operation_id, "expiresAt": record.expires_at_ms,
                "summary": summary, "boundAgent": snapshot.bound_agent,
                "processRunning": snapshot.running, "routes": list(snapshot.routes),
                "credentialRemoved": snapshot.remove_credential and snapshot.credential_digest is not None}
    except Exception as error:
        raise _failure(service, error) from error


def execute(
    app: AdapterPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> dict[str, Any]:
    caller, session = confirmation_caller(app, params, trusted_message_origin)
    registry = app.adapter_remove_previews
    record = registry.lookup(EXECUTE, params, caller=caller, session=session)
    if record.claimed:
        if record.result is None:
            raise DaemonRequestError(ipc_errors.OPERATION_IN_PROGRESS, "deletion is not settled")
        if record.result.get("ok") is False:
            raise DaemonRequestError(record.result["code"], record.result["message"])
        return dict(record.result)
    claimed = False

    def confirm(digest):
        nonlocal claimed
        receipt = registry.claim(EXECUTE, params, caller=caller, session=session,
                                 resource_version=digest, expected_digest=record.params_digest)
        if receipt.completed:
            raise DaemonRequestError(ipc_errors.OPERATION_IN_PROGRESS, "deletion was already submitted")
        claimed = True

    service = app.adapter_removal_service()
    try:
        result = service.execute(record.params["name"], record.resource_version,
                                 record.operation_id, caller, confirm)
        registry.complete(record.operation_id, result)
        return result
    except BaseException as error:
        failure = _failure(service, error)
        if claimed:
            registry.complete(record.operation_id, {"ok": False, "code": failure.code, "message": str(failure)})
        if not isinstance(error, Exception):
            raise
        raise failure from error


BINDINGS = ((PREVIEW, preview), (EXECUTE, execute))
