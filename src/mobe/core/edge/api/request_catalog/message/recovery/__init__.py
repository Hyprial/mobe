"""A local administrator may authorize one fresh attempt, never generic retry."""

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ....ports import MessagePort
from ...registry import BoundMethod


def _object(fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


_STRING = {"type": "string", "minLength": 1}
_ATTEMPT = {"type": "integer", "minimum": 1}
_KEY = {"member": _STRING, "deliveryId": _STRING}
ROW = _object({**_KEY, "attempt": _ATTEMPT, "state": {"enum": ["unknown", "confirmed", "retry_authorized"]}})
AFTER = {"type": "integer", "minimum": 0, "maximum": 9223372036854775807}
RETRY = MethodSpec(
    name="message.member_delivery.retry", owner="daemon.inbox",
    params_schema=_object({"recipient": _STRING, **_KEY, "expectedAttempt": _ATTEMPT,
                           "acceptPossibleDuplicate": {"const": True, "description": "Native injection may happen twice."}}),
    result_schema=_object({"ok": {"const": True}, "authorized": {"const": True}}),
    errors=(MethodError(ipc_errors.LOCAL_OPERATOR_REQUIRED), MethodError(ipc_errors.INBOX_CONTENT_INVALID),
            MethodError(ipc_errors.SERVICE_UNAVAILABLE),
            MethodError(ipc_errors.INVALID_ARGUMENT,
            _object({"reason": {"enum": ["not_found", "attempt_mismatch", "not_unknown", "not_pending"]}}))),
    mode="unary", mutates=True, retry="never", audience=("local-operator",), http_exposed=False,
    confirmation="none", idempotency=IdempotencySpec(mode="never", scope="member-delivery-attempt"),
)


def _admit(app: MessagePort, params, *, trusted_message_origin=None):
    app.admit_member_delivery_retry(params, trusted_message_origin)


def _retry(app: MessagePort, params, *, trusted_message_origin=None):
    return app.retry_delivery_to_member(params)


BINDING = BoundMethod(RETRY, _retry, preauthorize=_admit)
