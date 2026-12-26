"""IPC-only MethodSpecs for message consumers and outbox pruning."""

from __future__ import annotations

from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ...address_errors import AGENT_ADDRESS_RETIRED_ERROR, TARGET_UNRESOLVED_ERROR
from ...conversations import REMOVED_REASON
from ...daemon.declared import OUTCOME_UNKNOWN_ERROR
from . import schemas

COMMON_ERRORS = (
    MethodError(ipc_errors.INVALID_ARGUMENT, schemas.INVALID_ARGUMENT_DATA),
    MethodError(ipc_errors.CALLER_NOT_AUTHORIZED),
    MethodError(ipc_errors.SENDER_NOT_AUTHENTICATED, schemas.CLAIMED_IDENTITY_DATA),
    MethodError(ipc_errors.SENDER_UNRESOLVED, schemas.SENDER_DATA),
    MethodError(ipc_errors.AMBIGUOUS_TARGET, schemas.AMBIGUOUS_TARGET_DATA),
    AGENT_ADDRESS_RETIRED_ERROR,
    MethodError(ipc_errors.INVALID_AGENT_NAME),
    MethodError(ipc_errors.STALE_SESSION),
    MethodError(ipc_errors.SESSION_SUPERSEDED),
)
INBOX_ERRORS = COMMON_ERRORS + (MethodError(ipc_errors.INBOX_CONTENT_INVALID),)
_REPLY_INBOX_ERRORS = tuple(
    MethodError(error.code, schemas.REPLY_INVALID_ARGUMENT_DATA)
    if error.code == ipc_errors.INVALID_ARGUMENT else error
    for error in INBOX_ERRORS
)
MESSAGE_AUDIENCE = ("local-operator", "bound-agent", "adapter", "internal")
OUTBOX_AUDIENCE = ("local-operator", "bound-agent")


def _spec(
    name: str,
    params_schema: dict[str, Any],
    result_schema: dict[str, Any],
    errors: tuple[MethodError, ...],
    *,
    mutates: bool,
    scope: str,
    audience: tuple[str, ...] = MESSAGE_AUDIENCE,
) -> MethodSpec:
    return MethodSpec(
        name=name,
        owner="daemon.inbox",
        params_schema=params_schema,
        result_schema=result_schema,
        errors=errors,
        mode="unary",
        mutates=mutates,
        retry="never" if mutates else "safe",
        audience=audience,
        http_exposed=False,
        confirmation="none",
        ipc_param_validation="handler",
        idempotency=IdempotencySpec(mode="never" if mutates else "safe", scope=scope),
    )


PENDING_LIST_SPEC = _spec(
    "message.pending.list",
    schemas.PENDING_LIST_PARAMS,
    schemas.PENDING_LIST_RESULT,
    INBOX_ERRORS,
    mutates=True,
    scope="consumer-pending-list-fetch",
)
PENDING_WAIT_SPEC = _spec(
    "message.pending.wait",
    schemas.PENDING_WAIT_PARAMS,
    schemas.PENDING_WAIT_RESULT,
    INBOX_ERRORS,
    mutates=False,
    scope="consumer-pending-wait",
)
READ_BODY_SPEC = _spec(
    "message.read_body",
    schemas.MESSAGE_ID_PARAMS,
    schemas.READ_BODY_RESULT,
    INBOX_ERRORS
    + (
        MethodError(
            ipc_errors.MESSAGE_BODY_UNAVAILABLE,
            schemas.MESSAGE_BODY_UNAVAILABLE_DATA,
        ),
    ),
    mutates=True,
    scope="consumer-message-body-fetch",
)
SETTLE_HINT_SPEC = _spec(
    "message.settle_hint",
    schemas.MESSAGE_ID_PARAMS,
    schemas.SETTLE_HINT_RESULT,
    COMMON_ERRORS,
    mutates=False,
    scope="consumer-settlement-hint",
)
ACK_SPEC = _spec(
    "message.ack",
    schemas.MESSAGE_ID_PARAMS,
    schemas.ACK_RESULT,
    INBOX_ERRORS,
    mutates=True,
    scope="consumer-message-acknowledgement",
)
REPLY_SPEC = _spec(
    "message.reply",
    schemas.REPLY_PARAMS,
    schemas.REPLY_RESULT,
    _REPLY_INBOX_ERRORS
    + (
        MethodError(ipc_errors.SUMMARY_REQUIRED, schemas.SUMMARY_REQUIRED_DATA),
        MethodError(ipc_errors.MESSAGE_REPLY_RESOURCES_UNSUPPORTED),
        MethodError(ipc_errors.MESSAGE_REPLY_UNAVAILABLE, schemas.TARGET_DATA),
        MethodError(ipc_errors.TARGET_IS_NODE, schemas.TARGET_DATA),
        TARGET_UNRESOLVED_ERROR,
        MethodError(ipc_errors.CONVERSATION_NOT_FOUND, schemas.CONVERSATION_DATA),
        MethodError(
            ipc_errors.CONVERSATION_NOT_MEMBER,
            {
                **schemas.CONVERSATION_DATA,
                "properties": {**schemas.CONVERSATION_DATA["properties"], "reason": REMOVED_REASON},
            },
        ),
        OUTCOME_UNKNOWN_ERROR,
    ),
    mutates=True,
    scope="consumer-message-reply",
)
OUTBOX_PRUNE_SPEC = _spec(
    "outbox.prune",
    schemas.OUTBOX_PRUNE_PARAMS,
    schemas.OUTBOX_PRUNE_RESULT,
    (MethodError(ipc_errors.INVALID_ARGUMENT), MethodError(ipc_errors.DAEMON_ERROR)),
    mutates=True,
    scope="outbox-terminal-prune",
    audience=OUTBOX_AUDIENCE,
)

SPECS = (
    PENDING_LIST_SPEC,
    PENDING_WAIT_SPEC,
    READ_BODY_SPEC,
    SETTLE_HINT_SPEC,
    ACK_SPEC,
    REPLY_SPEC,
    OUTBOX_PRUNE_SPEC,
)
