"""Declared userKey IPC method specifications and app-delegating handlers."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ...ports import UserAccountPort

METHODS = frozenset({"userKey.sign", "userKey.status", "userKey.rotate", "userKey.revoke", "userKey.renew"})

_ERRORS = tuple(MethodError(code=code, description=description) for code, description in (
    (ipc_errors.CALLER_NOT_AUTHORIZED, "The purpose or lifecycle operation is not open to this caller."),
    (ipc_errors.LOCAL_OPERATOR_REQUIRED, "The request did not arrive over this home's local IPC socket."),
    (ipc_errors.USER_KEY_ABSENT, "No local user key."),
    (ipc_errors.USER_KEY_UNBOUND, "Trusted signing or lifecycle prerequisite unavailable."),
    (ipc_errors.USER_KEY_BINDING_EXPIRED, "Verified binding freshness expired."),
    (ipc_errors.USER_KEY_QUARANTINED, "Copied identity or unsafe local storage."),
    (ipc_errors.PURPOSE_UNKNOWN, "Purpose not in the closed registry."),
    (ipc_errors.PAYLOAD_INVALID, "Payload does not match the purpose schema."),
    (ipc_errors.RATE_LIMITED, "Caller-purpose rate limit reached."),
    (ipc_errors.INVALID_ARGUMENT, "IPC parameters do not match the declared schema."),
))

_STATUS = {"type": "object", "properties": {
    "keyId": {"type": ["string", "null"]}, "publicKey": {"type": ["string", "null"]},
    "state": {"enum": ["absent", "unavailable", "unbound", "bound", "quarantined", "retired"]},
    "bindingExp": {"type": ["number", "null"]}, "revocationSeq": {"type": ["integer", "null"]},
}, "required": ["keyId", "publicKey", "state", "bindingExp", "revocationSeq"], "additionalProperties": False}


def _spec(method: str) -> MethodSpec:
    properties: dict[str, Any] = {}
    required: list[str] = []
    if method == "userKey.sign":
        properties = {"purpose": {"type": "string", "maxLength": 128}, "payload": {"type": "object"},
                      "actor": {"type": "string"}, "sessionRef": {"type": "string"}}
        required = ["purpose", "payload"]
    elif method == "userKey.revoke":
        properties = {"deviceUid": {"type": "string", "minLength": 1, "maxLength": 128}}
        required = ["deviceUid"]
    return MethodSpec(
        name=method, owner="daemon.user-key",
        params_schema={"type": "object", "properties": properties,
                       "required": required, "additionalProperties": False},
        result_schema=_STATUS if method == "userKey.status" else {"type": "object", "properties": {
            "envelope": {"type": "object"}}, "required": ["envelope"], "additionalProperties": False},
        errors=_ERRORS, mode="unary", mutates=method != "userKey.status",
        retry="safe" if method == "userKey.status" else "never",
        audience=("local-operator",), http_exposed=False, confirmation="none",
        idempotency=IdempotencySpec(mode="safe" if method == "userKey.status" else "never",
                                   scope="local-user-key"))


def preauthorize(
    method: str, app: UserAccountPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> None:
    app.preauthorize_user_key(method, params, trusted_message_origin=trusted_message_origin)


def handle(
    method: str, app: UserAccountPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.dispatch_user_key(method, params, trusted_message_origin=trusted_message_origin)


USER_KEY_BINDINGS = tuple((_spec(method), partial(handle, method)) for method in sorted(METHODS))

__all__ = ["METHODS", "USER_KEY_BINDINGS", "handle", "preauthorize"]
