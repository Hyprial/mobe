"""The local-operator organization display-name write declaration."""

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

from .wire import ORG_ACTOR_TIMEOUT_ERROR, UNAVAILABLE_DATA, UNKNOWN_SPACE_DATA

RENAME_PARAMS = {
    "type": "object",
    "properties": {
        "spaceId": {"type": "string", "minLength": 1},
        "name": {"type": "string", "minLength": 1},
    },
    "required": ["spaceId", "name"],
    "additionalProperties": False,
}

RENAME_RESULT = {
    "type": "object",
    "properties": {
        "spaceId": {"type": "string", "minLength": 1},
        "name": {"type": "string", "minLength": 1},
    },
    "required": ["spaceId", "name"],
    "additionalProperties": False,
}

ORG_RENAME_SPEC = MethodSpec(
    name="org.rename",
    owner="daemon.org",
    params_schema=RENAME_PARAMS,
    result_schema=RENAME_RESULT,
    errors=(
        MethodError(
            ipc_errors.INVALID_ARGUMENT,
            description="the target identity or display name is invalid",
        ),
        MethodError(
            "ORG_ACTION_NOT_AUTHORIZED",
            description="the current principal is not the active bound org owner",
        ),
        MethodError(
            "unknown-space",
            UNKNOWN_SPACE_DATA,
            description="the canonical directory UUID is not joined here",
        ),
        MethodError(
            "unavailable",
            UNAVAILABLE_DATA,
            description="the binding or committed metadata could not be read",
        ),
        ORG_ACTOR_TIMEOUT_ERROR,
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    idempotency=IdempotencySpec(mode="never", scope="org-rename"),
)


def org_rename(
    app: Any,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> dict[str, str]:
    from mobe.core.domain.cells.kinds.org.network.request.operations import ipc_org_rename

    return ipc_org_rename(app, dict(params))


__all__ = ["ORG_RENAME_SPEC", "org_rename"]
