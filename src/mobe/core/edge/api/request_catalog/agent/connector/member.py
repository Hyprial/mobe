"""Only the already authenticated communication program can exercise these methods."""

from dataclasses import dataclass
from functools import partial

from mobe.core.runtime.harness import external_protocol
from mobe.core.runtime.ports import external_wire
from mobe.kernel import DaemonRequestError, IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ...registry import BoundMethod, MethodRegistry
from . import _DIGEST, _REF, _TEXT, _TRUE, _list, _object

_OP = {"type": "string", "pattern": "^[A-Za-z0-9_.-]{1,128}$"}
_ID = {"deliveryId": _REF}
_KIND = {"kind": {"enum": ["direct", "mention"]}}
_ROW = {**_ID, "conversationId": _TEXT, "to": _TEXT, **_KIND, "groupMessageId": _TEXT}
_REMINDER = _object({
    "status": {"enum": ["available", "unavailable", "unknown", "accepted", "retry_authorized"]},
    "operation": _OP,
}, "operation")
_PAGE = _object({
    "deliveries": _list(_object({**_ROW, "reminder": _REMINDER}, "groupMessageId")),
    "cursor": {"anyOf": [_DIGEST, {"type": "null"}]},
})
_BODY = _object({
    **_ROW, "from": _TEXT, "intent": {"enum": ["request", "reply"]},
    "untrusted": _TRUE, "message": {"type": "string"},
}, "groupMessageId")
_UNKNOWN = _object({"status": {"const": "unknown"}})
_SEND = _object({"status": {"const": "accepted"}, "messageId": _TEXT, "conversationId": _TEXT})
_REPLY = _object({"status": {"const": "replied"}, "messageId": _TEXT, "replyMessageId": _TEXT})
_ACK = _object({"status": {"const": "acknowledged"}, "messageId": _TEXT})
_SUBMIT = _object({"status": {"const": "submit"}, "operation": _OP, "prompt": {"const": external_wire.PROMPT}})
_WRITE = {"message": _TEXT, "summary": _TEXT}
_RECEIPT = {"oneOf": [
    _object({**_ID, "status": {"const": "accepted"}, "receipt": _REF}),
    _object({**_ID, "status": {"const": "unknown"}}),
]}
_ACTIONS = {
    "list": (_object({"cursor": _DIGEST}, "cursor"), _PAGE),
    "preview": (_object(_ID), _BODY),
    "result": (_object({"operation": _OP}), {"oneOf": [_UNKNOWN, _SEND, _REPLY, _ACK]}),
    "send": (_object({"to": _REF, **_WRITE}, "summary"), {"oneOf": [_SEND, _UNKNOWN]}),
    "reply": (_object({**_ID, **_WRITE}, "summary"), {"oneOf": [_REPLY, _UNKNOWN]}),
    "ack": (_object(_ID), {"oneOf": [_ACK, _UNKNOWN]}),
    "wake": (_object(_ID), {"oneOf": [_SUBMIT, _REMINDER]}),
    "acceptance": (_RECEIPT, _REMINDER),
}


@dataclass(frozen=True, slots=True)
class _Verified:
    handle: object
    call: external_protocol.Call


def _admit(action, port, params, *, trusted_message_origin=None):
    if (trusted_message_origin != "connector" or not isinstance(port, _Verified)
            or port.call.action != action or params != _arguments(port.call)):
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "A verified communication session is required")


def _arguments(call):
    return {"operation": call.operation, "params": call.params}


def _invoke(port, params, *, trusted_message_origin=None):
    try:
        return {"result": port.handle(port.call)}
    except DaemonRequestError:
        raise DaemonRequestError(ipc_errors.DAEMON_ERROR, "Member operation refused") from None


def _binding(action, params, result):
    read = action in {"list", "preview", "result"}
    retry = "safe" if read else "never"
    spec = MethodSpec(
        name="agent.connector." + action, owner="daemon.agents",
        params_schema=_object({"operation": _OP, "params": params}),
        result_schema=_object({"result": result}),
        errors=tuple(MethodError(code) for code in (
            ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.INVALID_ARGUMENT, ipc_errors.DAEMON_ERROR,
        )),
        mutates=not read, retry=retry, audience=("bound-agent",), http_exposed=False,
        idempotency=IdempotencySpec(mode=retry, scope="communication-member"),
    )
    return BoundMethod(spec, _invoke, preauthorize=partial(_admit, action))


COMMUNICATION_REGISTRY = MethodRegistry.from_bindings(
    tuple(_binding(action, *schemas) for action, schemas in _ACTIONS.items())
)


def invoke_member_action(handle, call):
    if type(call) is not external_protocol.Call or call.action not in _ACTIONS:
        raise PermissionError("Unsupported communication action")
    return COMMUNICATION_REGISTRY.invoke(
        _Verified(handle, call), "agent.connector." + call.action, _arguments(call),
        trusted_message_origin="connector",
    )["result"]
