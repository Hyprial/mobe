"""Org removal MethodSpecs (org-lifecycle batch 1).

This batch declares the member lifecycle methods that really exist in the
legacy IPC router: leave, remove and delete; the ``org.execute`` join alias
was removed on 2026-12-10 and ``org.join`` is declared with the other org writes.  Each
handler forwards to the existing ``ipc_org_*`` entry point; no lifecycle or
authorization logic is copied.  ``org.delete`` is the OC7 two-phase deletion:
a preview call binds a durable journal operation, and only the confirmation
carrying its ``operationId`` executes (tombstone, tailnet shutdown, cleanup).
Declared call deadline (2026-12-11): ``org.leave`` declares
``call_timeout_seconds=60`` because it waits up to 5 s for leave-record flush
plus up to 30 s for forwarding-cadence detach. Since 2026-12-24 it first takes
up to 5 s to withdraw this device's Agent documents, so these parts add up to 40 s.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import (
    HttpBinding,
    IdentityBinding,
    IdempotencySpec,
    MethodError,
    MethodSpec,
    ipc_errors,
)

from .wire import ORG_ACTOR_TIMEOUT_ERROR

JsonObject = dict[str, Any]

_ORG = {"type": "string", "minLength": 1}
_STRING = {"type": "string"}
_BOOL = {"type": "boolean"}
_INT = {"type": "integer"}

_EMPTY_PARAMS = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_LEAVE_PARAMS = {
    "type": "object",
    "properties": {
        "org": _ORG,
        "confirmed": _BOOL,
        "operationId": _ORG,
        "deviceIds": {"type": "array", "items": _ORG},
    },
    "required": ["org"],
    "additionalProperties": False,
}

_REMOVE_PARAMS = {
    "type": "object",
    "properties": {
        "org": _ORG,
        "user": _ORG,
        "confirmed": _BOOL,
        "operationId": _ORG,
        "deviceIds": {"type": "array", "items": _ORG},
    },
    "required": ["org", "user"],
    "additionalProperties": False,
}

_DELETE_PARAMS = {
    "type": "object",
    "properties": {
        "org": _ORG,
        "confirmed": _BOOL,
        "operationId": _ORG,
    },
    "required": ["org"],
    "additionalProperties": False,
}

_AMBIGUOUS_SPACE_DATA = {
    "type": "object",
    "properties": {
        "org": _STRING,
        "space": _STRING,
        "count": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
    "anyOf": [
        {"type": "object", "required": ["space", "count"]},
        {"type": "object", "required": ["org"]},
    ],
}

_UNKNOWN_SPACE_DATA = {
    "type": "object",
    "properties": {
        "org": _STRING,
        "space": _STRING,
        "spaceId": _STRING,
        "reason": _STRING,
    },
    "additionalProperties": False,
    "anyOf": [
        {"type": "object", "required": ["spaceId"]},
        {"type": "object", "required": ["org", "space"]},
        {"type": "object", "required": ["org", "reason"]},
    ],
}

_UNAVAILABLE_DATA = {
    "type": "object",
    "properties": {"message": _STRING, "spaceId": _STRING},
    "additionalProperties": False,
}

_NOT_A_MEMBER_DATA = {
    "type": "object",
    "properties": {"spaceId": _STRING, "reason": _STRING},
    "additionalProperties": False,
}

_SPACE_ONLY_DATA = {
    "type": "object",
    "properties": {"spaceId": _STRING},
    "additionalProperties": False,
}

_REVISION_REFRESH = {
    "type": "object",
    "properties": {
        "oldRevision": _INT,
        "newRevision": _INT,
        "remainingDeviceIds": {"type": "array", "items": _ORG},
        "alreadyRemovedDeviceIds": {"type": "array", "items": _ORG},
        "unselectedDeviceIds": {"type": "array", "items": _ORG},
    },
    "required": [
        "oldRevision",
        "newRevision",
        "remainingDeviceIds",
        "alreadyRemovedDeviceIds",
        "unselectedDeviceIds",
    ],
    "additionalProperties": False,
}

_REVISION_AUDIT = {
    "type": "object",
    "properties": {
        "oldRevision": _INT,
        "newRevision": _INT,
        "remainingDeviceIds": {"type": "array", "items": _ORG},
        "alreadyRemovedDeviceIds": {"type": "array", "items": _ORG},
        "unselectedDeviceIds": {"type": "array", "items": _ORG},
        "confirmedAtMs": _INT,
        "operator": _STRING,
        "operatorDeviceId": _STRING,
    },
    "required": [
        "oldRevision",
        "newRevision",
        "remainingDeviceIds",
        "alreadyRemovedDeviceIds",
        "unselectedDeviceIds",
        "confirmedAtMs",
        "operator",
        "operatorDeviceId",
    ],
    "additionalProperties": False,
}

_REMOVAL_RESULT = {
    "type": "object",
    "properties": {
        "org": _ORG,
        "spaceId": _ORG,
        "user": _STRING,
        "operationId": _STRING,
        "tailnetId": _STRING,
        "owner": _STRING,
        "deviceIds": {"type": "array", "items": _ORG},
        "expectedRevision": _INT,
        "authorityDeviceId": _STRING,
        "role": _STRING,
        "phase": {
            "type": "string",
            "enum": [
                "pending-confirmation",
                "pending-authority",
                "revision-conflict",
                "revision-confirmation",
                "orgfs-pending",
                "tailnet-pending",
                "complete",
            ],
        },
        "reason": _STRING,
        "confirmed": _BOOL,
        "targetIdentityDigests": {
            "type": "object",
            "additionalProperties": {"type": "string"},
        },
        "targetKeyDigests": {"type": "array", "items": _STRING},
        "revisionRefresh": _REVISION_REFRESH,
        "revisionAudit": {"type": "array", "items": _REVISION_AUDIT},
        "pendingDeviceIds": {"type": "array", "items": _ORG},
        "revisionConflictProof": _STRING,
        "upperLayerReceipt": _STRING,
        "zenohDeny": _STRING,
        "tailnetUnchanged": {
            "type": "boolean",
            "description": (
                "True when the local tailnet is left unchanged (sub-org, personal target, "
                "shared root tailnet still referenced by another local org, or zero-device "
                "org.remove); false when org.leave detaches an exclusive root tailnet."
            ),
        },
        "result": {"type": "object"},
    },
    "required": ["org", "spaceId"],
    "additionalProperties": False,
}

_REMOVE_RESULT = {
    **_REMOVAL_RESULT,
    "properties": {
        **_REMOVAL_RESULT["properties"],
        "selectedDeviceIds": {"type": "array", "items": _ORG, "minItems": 1},
        "remainingDeviceIds": {"type": "array", "items": _ORG},
        "membershipAction": {"const": "preserved"},
    },
}

_DELETE_RESULT = {
    "type": "object",
    "properties": {
        "org": _ORG,
        "spaceId": _ORG,
        "operationId": _ORG,
        "phase": {
            "type": "string",
            "enum": [
                "pending-confirmation",
                "orgfs-pending",
                "tailnet-pending",
                "cleanup-pending",
                "revision-conflict",
                "complete",
            ],
        },
        "deviceIds": {"type": "array", "items": _ORG},
        "confirmed": _BOOL,
        "irreversible": _BOOL,
        "migrationDoc": _STRING,
        "expectedRevision": _INT,
        "authorityDeviceId": _STRING,
        "orgfsMarked": _BOOL,
        "tailnetPhase": {"type": ["string", "null"]},
        "tailnetClosed": _BOOL,
        "tailnetForgotten": _BOOL,
        "deletedRecord": _STRING,
        "mailboxClosePending": {
            "type": "boolean",
            "description": "True on a completed deletion when a durable mailbox close is pending in the background.",
        },
    },
    "required": [
        "org",
        "spaceId",
        "operationId",
        "phase",
        "deviceIds",
        "confirmed",
        "irreversible",
        "migrationDoc",
        "orgfsMarked",
        "tailnetPhase",
        "tailnetClosed",
        "tailnetForgotten",
    ],
    "additionalProperties": False,
}


def _error(code: str, data: Mapping[str, Any] | None = None, description: str = "") -> MethodError:
    return MethodError(code, data, description)


_REMOVAL_ERRORS = (
    _error(ipc_errors.INVALID_ARGUMENT, description="no data"),
    ORG_ACTOR_TIMEOUT_ERROR,
    _error("ORG_ACTION_NOT_AUTHORIZED", description="the owner policy denies this removal"),
    _error("ambiguous-space", _AMBIGUOUS_SPACE_DATA, "more than one space carries the org name"),
    _error("unknown-space", _UNKNOWN_SPACE_DATA, "the org space disappeared"),
    _error("unavailable", _UNAVAILABLE_DATA, "orgfs is closing"),
    _error("LAST_AUTHORITY_REFUSED", description="an authority cannot be removed this way"),
    _error("SELF_REVOKE_REFUSED", description="the local device needs an explicit self-leave"),
    _error("REMOVAL_CONFIRMATION_STALE", description="the preview changed; confirm again"),
    _error("REVISION_CONFLICT", description="the sidecar revision changed; confirm again"),
    _error("OPERATION_CONFLICT", description="the journal cannot prove the original targets"),
    _error("MEMBER_CONFLICT", description="a target row conflicts with the journal"),
    _error("MEMBERSHIP_NOT_INITIALIZED", description="the tailnet is not initialized"),
    _error(ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, description="the sidecar missed the request budget"),
    _error(
        "MEMBERSHIP_STORE_INVALID",
        description="the membership store cannot be read",
    ),
    _error("AUTHORITY_REQUIRED", description="resume this removal on the pinned authority"),
    _error(
        "AUTHORITY_UNREACHABLE",
        description="the forwarding supervisor has no live sidecar address",
    ),
    _error("DEVICE_RECORD_MISSING", description="no local device record exists"),
    _error("FORWARDING_UNAVAILABLE", description="forwarding is not configured"),
    _error(
        "SIDECAR_PROTOCOL_MISMATCH",
        description="the sidecar speaks an unsupported protocol version",
    ),
    _error("not-owner", _SPACE_ONLY_DATA, "the daemon author does not own the space"),
    _error(
        "not-a-member",
        _NOT_A_MEMBER_DATA,
        "the space membership row is missing or read-only",
    ),
    _error(ipc_errors.ORG_CELL_UNBOUND, description="legacy org without an org cell; see the migration guide"),
    _error(ipc_errors.ORG_ALREADY_DELETED, description="the org is already deleted on this home"),
    _error("ORG_NETWORK_ERROR", description="an unexpected org-network failure"),
)

def org_leave(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_leave

    return ipc_org_leave(app, dict(params))


def org_remove(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_remove

    return ipc_org_remove(app, dict(params))


def org_delete(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> JsonObject:
    from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_delete

    return ipc_org_delete(app, dict(params))


ORG_LEAVE_SPEC = MethodSpec(
    name="org.leave",
    owner="daemon.org",
    params_schema=_LEAVE_PARAMS,
    result_schema=_REMOVAL_RESULT,
    errors=_REMOVAL_ERRORS,
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-leave"),
    call_timeout_seconds=60,
)

ORG_REMOVE_SPEC = MethodSpec(
    name="org.remove",
    owner="daemon.org",
    params_schema=_REMOVE_PARAMS,
    result_schema=_REMOVE_RESULT,
    errors=(*_REMOVAL_ERRORS, _error("INVALID_STATUS", description="the membership status is incomplete or malformed")),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-remove"),
)

ORG_DELETE_SPEC = MethodSpec(
    name="org.delete",
    owner="daemon.org",
    params_schema=_DELETE_PARAMS,
    result_schema=_DELETE_RESULT,
    errors=(
        _error(ipc_errors.INVALID_ARGUMENT, description="no data"),
        ORG_ACTOR_TIMEOUT_ERROR,
        _error("ORG_ACTION_NOT_AUTHORIZED", description="only the owner may delete"),
        _error(ipc_errors.ORG_ALREADY_DELETED, description="the org is already deleted on this home"),
        _error("REMOVAL_CONFIRMATION_STALE", description="the preview changed; confirm again"),
        _error("REVISION_CONFLICT", description="the tailnet revision changed; re-run the preview"),
        _error("ambiguous-space", _AMBIGUOUS_SPACE_DATA, "more than one space carries the name"),
        _error("unknown-space", _UNKNOWN_SPACE_DATA, "the org space disappeared"),
        _error("unavailable", _UNAVAILABLE_DATA, "orgfs is closing"),
        _error("MEMBERSHIP_NOT_INITIALIZED", description="the tailnet is not initialized"),
        _error(ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, description="the sidecar missed the request budget"),
        _error(
            "MEMBERSHIP_STORE_INVALID",
            description="the membership store cannot be read",
        ),
        _error("AUTHORITY_REQUIRED", description="delete runs on the pinned tailnet authority"),
        _error("AUTHORITY_UNREACHABLE", description="the forwarding supervisor has no live sidecar address"),
        _error("OPERATION_CONFLICT", description="the sidecar holds a different receipt for this operation"),
        _error("MEMBERSHIP_LIMIT_EXCEEDED", description="the membership frame exceeds the sidecar limit"),
        _error("BAD_REQUEST", description="the sidecar rejected the membership request"),
        _error(
            "FORWARD_PROTOCOL",
            description=(
                "the forwarding sidecar was overloaded, exited, closed its pipe, sent an invalid reply "
                "or reported an unspecified failure"
            ),
        ),
        _error(
            "SIDECAR_PROTOCOL_MISMATCH",
            description="the sidecar speaks an unsupported protocol version",
        ),
        _error(
            "MEMBERSHIP_BACKUP_FAILED",
            description="the tailnet shutdown backup could not be written",
        ),
        _error("ORG_NETWORK_ERROR", description="an unexpected org-network failure"),
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-delete"),
)


BATCH1_ORG_BINDINGS = (
    (ORG_DELETE_SPEC, org_delete),
    (ORG_LEAVE_SPEC, org_leave),
    (ORG_REMOVE_SPEC, org_remove),
)

__all__ = [
    "BATCH1_ORG_BINDINGS",
    "ORG_DELETE_SPEC",
    "ORG_LEAVE_SPEC",
    "ORG_REMOVE_SPEC",
    "org_delete",
    "org_leave",
    "org_remove",
]
