"""Local operator declarations for mailbox-mediated organization admission."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import DaemonRequestError, HttpBinding, IdempotencySpec, IdentityBinding, MethodError, MethodSpec, ipc_errors

from ..wire import UNKNOWN_SPACE_DATA

_TEXT = {"type": "string", "minLength": 1}
_FLAG = {"type": "boolean"}
_DELAY = {"type": "integer", "minimum": 1}
_ADDRESS = {"type": "string", "pattern": "^mobe-org:v1:[A-Za-z0-9_-]+$"}


def _record(**properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


ORG_REQUEST_PARAMS = _record(address=_ADDRESS)
_POLICY = _record(org=_TEXT, accept=_FLAG)
_CLOSED = MethodError(ipc_errors.ORG_REQUESTS_CLOSED, description="membership requests are closed")
_CHANGED = MethodError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, description="obtain a new organization address")
_IDENTITY = MethodError(ipc_errors.IDENTITY_UNBOUND, description="sign in to the deployment that issued the address")
_UNAVAILABLE = MethodError(ipc_errors.SERVICE_UNAVAILABLE, description="the mailbox service is unavailable")
_LIMIT = MethodError(ipc_errors.RATE_LIMITED, _record(retryAfterMs=_DELAY), "retry after the indicated delay")
ORG_REQUEST_ERRORS = (
    _CLOSED, _CHANGED, _IDENTITY, _UNAVAILABLE, _LIMIT,
    MethodError(ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED,
                description="the signed owner name cannot be represented as a membership principal"),
    MethodError(ipc_errors.REQUEST_PENDING, _record(requestId=_TEXT, retryAfterMs=_DELAY),
                "repeat org.request with the same address after the indicated delay"),
    MethodError(ipc_errors.REQUEST_EXPIRED, description="the membership request or approved invitation expired"),
    MethodError("MEMBER_REVOKED", description="the requesting device's membership was revoked"),
    MethodError("MEMBER_UNKNOWN", description="joining the child organization requires active parent membership"),
)

_ACCESS_ERRORS = (
    MethodError(ipc_errors.INVALID_ARGUMENT, description="invalid organization or request policy"),
    MethodError("unknown-space", UNKNOWN_SPACE_DATA, "the organization has no local directory"),
    MethodError("ORG_ACTION_NOT_AUTHORIZED", description="the principal cannot perform this action"),
    MethodError("AUTHORITY_UNREACHABLE", description="the organization authority is unavailable"),
    MethodError(ipc_errors.IDENTITY_CONFLICT, description="the deployment issuer or local identity changed"),
    _IDENTITY, _UNAVAILABLE,
)

ORG_ADDRESS_SPEC = MethodSpec(
    name="org.address", owner="daemon.org", params_schema=_record(org=_TEXT),
    result_schema=_record(org=_TEXT, issuer=_TEXT, mailboxId=_TEXT,
                          authorityServerPublic={"type": "string", "pattern": "^nodekey:[0-9a-f]{64}$"},
                          address=_ADDRESS),
    errors=(*_ACCESS_ERRORS, _CLOSED), mode="unary", mutates=False, retry="safe",
    audience=("local-operator",), http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none", idempotency=IdempotencySpec(mode="safe", scope="org-address-read"),
)

ORG_REQUEST_POLICY_SPEC = MethodSpec(
    name="org.request_policy.set", owner="daemon.org", params_schema=_POLICY, result_schema=_POLICY,
    errors=(*_ACCESS_ERRORS, _LIMIT), mode="unary", mutates=True, retry="never", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")), confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-request-policy"),
)


def _admission(app: Any):
    port = getattr(app, "org_request_admission", None)
    if port is None:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "organization request service is unavailable")
    return port


def org_address(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    return _admission(app).address(params["org"])


def org_request_policy_set(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    return _admission(app).set_policy(params["org"], params["accept"])


def org_request(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    return _admission(app).request(params["address"])
