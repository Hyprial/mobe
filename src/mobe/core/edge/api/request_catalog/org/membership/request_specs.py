"""Local operator declarations for mailbox-mediated organization admission.

Decision (2026-12-10, org.request cause): ``org.request`` answers a
membership request that could not complete as ``SERVICE_UNAVAILABLE`` with
``{phase, reason}``.  ``phase`` names the step that failed and ``reason`` how
(``timeout``, ``refused``, or ``invalid`` for an unusable step cap).  The data
is declared here because the registry turns undeclared data on a declared
code into ``DAEMON_ERROR``, which is how the real cause used to disappear.
``org.address`` keeps the bare ``SERVICE_UNAVAILABLE``. The two mailbox
creation paths distinguish the account's open mailbox limit from a
temporary rate limit.

Decision (2026-12-21, mailbox cause): ``org.invite`` with an account check
and ``org.request_policy.set`` answer other mailbox failures as
``SERVICE_UNAVAILABLE`` with their own ``{phase, reason}``.  An issuer step
is ``discovery``, ``token`` or ``mailbox``; ``local-state`` is this device's
mailbox records; ``daemon`` is an unexpected error.  An issuer failure is no
longer reported as ``AUTHORITY_UNREACHABLE``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import DaemonRequestError, HttpBinding, IdempotencySpec, IdentityBinding, MethodError, MethodSpec, ipc_errors

from ....ports import OrgPort, OrgRequestService
from ..wire import UNKNOWN_SPACE_DATA
from .schemas import AUTHORITY_POLICY, DEVICE_IDS

_TEXT = {"type": "string", "minLength": 1}
_FLAG = {"type": "boolean"}
_DELAY = {"type": "integer", "minimum": 1}
_ADDRESS = {
    "type": "string",
    "pattern": "^mobe-org:v2:[A-Za-z0-9_-]+$",
    "description": "Canonical v2 organization address containing the directory UUID, issuer, mailbox ID and authority key.",
}
_STEP_PHASES = ("derive-key", "discovery", "token", "mailbox-post", "mailbox-read", "open-reply")
_EARLIER_REQUEST = {
    "description": "an earlier join request of this device is still being answered; join again with the same link "
                   "after the delay, at most once",
}


def _record(**properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _with_optional(record: dict[str, Any], **properties: dict[str, Any]) -> dict[str, Any]:
    return {**record, "properties": {**record["properties"], **properties}}


ORG_REQUEST_PARAMS = _record(address=_ADDRESS)
_POLICY = _record(org=_TEXT, accept=_FLAG)
_CLOSED = MethodError(ipc_errors.ORG_REQUESTS_CLOSED, description="membership requests are closed")
_CHANGED = MethodError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, description="obtain a new organization address")
_IDENTITY = MethodError(ipc_errors.IDENTITY_UNBOUND, description="sign in to the deployment that issued the address")
_UNAVAILABLE = MethodError(ipc_errors.SERVICE_UNAVAILABLE, description="the mailbox service is unavailable")
_CAUSE = _record(
    phase={"type": "string", "enum": ["budget", *_STEP_PHASES]},
    reason={"type": "string", "enum": ["timeout", "refused", "invalid"]},
)
_MAILBOX_CAUSE = _record(
    phase={"type": "string", "enum": ["discovery", "token", "mailbox", "local-state", "daemon"]},
    reason={"type": "string", "enum": [
        "timeout", "unreachable", "refused", "invalid-response", "unavailable", "unexpected",
    ]},
)
_MAILBOX_FAILED = MethodError(
    ipc_errors.SERVICE_UNAVAILABLE, _MAILBOX_CAUSE,
    "a mailbox step failed: phases discovery, token and mailbox are requests to the issuer, local-state is this "
    "device's mailbox records, and daemon is an unexpected error; no data means the service is not configured",
)
_REQUEST_FAILED = MethodError(
    ipc_errors.SERVICE_UNAVAILABLE, _CAUSE,
    "a step of the membership request ran out of time or was refused; phase budget with reason invalid "
    "means a configured step limit is unusable and nothing was sent",
)
_LIMIT = MethodError(ipc_errors.RATE_LIMITED, _record(retryAfterMs=_DELAY), "retry after the indicated delay")
_MAILBOX_LIMIT = MethodError(
    ipc_errors.ORG_MAILBOX_LIMIT_REACHED, description="the account has reached its open mailbox limit",
)
ORG_REQUEST_ERRORS = (
    _CLOSED, _CHANGED, _IDENTITY, _REQUEST_FAILED, _LIMIT,
    MethodError(ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED,
                description="the signed owner name cannot be represented as a membership principal"),
    MethodError(ipc_errors.REQUEST_PENDING, _record(requestId=_TEXT, retryAfterMs=_DELAY),
                "repeat org.request with the same address after the indicated delay"),
    MethodError(ipc_errors.REQUEST_EXPIRED,
                description="submit a fresh request for an expired or legacy name-bound membership request"),
    MethodError("MEMBER_REVOKED", description="the requesting device's membership was revoked"),
    MethodError("MEMBER_UNKNOWN", description="joining the child organization requires active parent membership"),
)

ACCOUNT_INVITE_ERRORS = (
    _IDENTITY, _MAILBOX_FAILED, _CHANGED, _MAILBOX_LIMIT, _LIMIT,
    MethodError(ipc_errors.IDENTITY_CONFLICT, description="the invitation issuer or local identity changed"),
    MethodError("AUTHORITY_UNREACHABLE", description="the organization authority is unavailable"),
)
ACCOUNT_JOIN_ERRORS = (
    _IDENTITY, _REQUEST_FAILED, _LIMIT,
    MethodError(ipc_errors.ORG_REQUESTS_CLOSED, description="the invitation mailbox is closed"),
    MethodError(ipc_errors.INVITE_SUPERSEDED, description="this device is using a newer invitation"),
    MethodError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, description="the invitation authority changed"),
    MethodError(ipc_errors.ORG_REQUEST_OWNER_UNSUPPORTED, description="the signed owner cannot join this organization"),
    MethodError(ipc_errors.REQUEST_PENDING, _with_optional(
                    _record(requestId=_TEXT, retryAfterMs=_DELAY),
                    earlierRequest={"type": "boolean", **_EARLIER_REQUEST}),
                "check this same invitation with org.join after the indicated delay; with earlierRequest an earlier "
                "request of this device is still being answered, wait that long and then join with the same link "
                "once more"),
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

ORG_AUTHORITY_CONFIGURE_SPEC = MethodSpec(
    name="org.authority.configure", owner="daemon.org",
    params_schema={
        "type": "object",
        "properties": {"org": _TEXT, "policy": AUTHORITY_POLICY, "add": _TEXT, "remove": _TEXT},
        "required": ["org"], "additionalProperties": False,
    },
    result_schema=_record(org=_TEXT, policy=AUTHORITY_POLICY, authorities=DEVICE_IDS),
    errors=(*_ACCESS_ERRORS,
            MethodError("LAST_AUTHORITY_REFUSED", description="the root must keep at least one authority"),
            MethodError("DEVICE_NOT_FOUND", description="the target must be an active member device"),
            MethodError("MEMBERSHIP_NOT_INITIALIZED", description="membership is not ready"),
            MethodError("ORG_NETWORK_ERROR", description="authority projection failed")),
    mode="unary", mutates=True, retry="never", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")), confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-authority-configure"),
)


def org_authority_configure(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_authority_configure

    return ipc_org_authority_configure(app, dict(params))


ORG_REQUEST_POLICY_SPEC = MethodSpec(
    name="org.request_policy.set", owner="daemon.org", params_schema=_POLICY, result_schema=_POLICY,
    errors=(*_ACCESS_ERRORS[:-1], _MAILBOX_FAILED, _LIMIT, _MAILBOX_LIMIT), mode="unary", mutates=True, retry="never", audience=("local-operator",),
    http_exposed=True, http_binding=HttpBinding(IdentityBinding("none")), confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-request-policy"),
)


def _admission(app: OrgPort) -> OrgRequestService:
    port = app.org_request_admission
    if port is None:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "organization request service is unavailable")
    return port


def org_address(app: OrgPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    return _admission(app).address(params["org"])


def org_request_policy_set(app: OrgPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    return _admission(app).set_policy(params["org"], params["accept"])


def org_request(app: OrgPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None):
    """Run one membership request under the method's declared deadline."""

    from .. import ORG_REQUEST_SPEC

    return _admission(app).request(
        params["address"], deadline_seconds=ORG_REQUEST_SPEC.call_timeout_seconds,
        declared_errors=ORG_REQUEST_SPEC.errors,
    )
