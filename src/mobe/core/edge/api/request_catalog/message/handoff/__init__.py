"""``message.handoff``: declared in full and deliberately not registered.

Decision notes:

- A cell member names a label and a text; the daemon routes them to the next
  member's inbox.  Agents must not see this yet, so ``BINDING`` is in no
  registry and no published contract file names the method.  The IPC and HTTP
  entries therefore answer it as an unknown method.
- ``retry`` is ``never`` because no generic client may repeat it on its own.  A
  caller that lost the answer may send the same request again: it joins the
  stored handoff and answers ``duplicate: true``.
- ``HandoffPort`` stays here and is not part of ``MessagePort``, because every
  member of that port must exist on the application.
- ``sourceSettled: false`` means the next member has the work and the caller's
  own row is still open; the same request again settles it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ...registry import BoundMethod
from ..consumer import schemas
from ..consumer.specs import INBOX_ERRORS

HANDOFF_REFUSALS = (
    "invalid_request",
    "not_current_hop",
    "no_next_member",
    "cell_not_ready",
    "cell_retired",
    "already_handed_off",
    "next_member_unavailable",
    "workflow_work",
)

_ID = {"type": "string", "minLength": 1}

HANDOFF_SPEC = MethodSpec(
    name="message.handoff",
    owner="daemon.inbox",
    params_schema=schemas.params_schema(
        {
            **schemas.COMMON_PARAMS,
            "messageId": schemas.ANY_JSON,
            "label": schemas.ANY_JSON,
            "message": schemas.ANY_JSON,
        }
    ),
    result_schema=schemas.object_schema(
        {
            "ok": {"const": True},
            "messageId": _ID,
            "handoffId": _ID,
            "to": _ID,
            "hop": {"type": "integer", "minimum": 1},
            "duplicate": {"type": "boolean"},
            "sourceSettled": {"type": "boolean"},
        },
        ("ok", "messageId", "handoffId", "to", "hop", "duplicate", "sourceSettled"),
    ),
    errors=(
        MethodError(
            ipc_errors.INVALID_ARGUMENT,
            schemas.object_schema(
                {
                    "sender": schemas.STRING,
                    "reason": {"type": "string", "enum": list(HANDOFF_REFUSALS)},
                }
            ),
        ),
        *(error for error in INBOX_ERRORS if error.code != ipc_errors.INVALID_ARGUMENT),
        MethodError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN),
    ),
    mode="unary",
    mutates=True,
    retry="never",
    audience=("bound-agent",),
    http_exposed=False,
    confirmation="none",
    ipc_param_validation="handler",
    idempotency=IdempotencySpec(mode="never", scope="cell-member-handoff"),
)


class HandoffPort(Protocol):
    def hand_off_cell_work(
        self, params: Mapping[str, Any], trusted_message_origin: str | None
    ) -> Any: ...


def _handoff(app: HandoffPort, params, *, trusted_message_origin=None):
    return app.hand_off_cell_work(params, trusted_message_origin)


BINDING = BoundMethod(HANDOFF_SPEC, _handoff)

__all__ = ["BINDING", "HANDOFF_REFUSALS", "HANDOFF_SPEC", "HandoffPort"]
