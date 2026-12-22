"""Keep the single current display grant inside one pinned browser session.

The daemon decides whether a reply is still valid. Only the relay of the
original turn can create a display candidate. Callers have no token field.
Consume the local grant before dispatch so a second click cannot race it.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from mobe.kernel import ipc_errors

from ..envelope import HostFailure, encode_json, loads_strict, relay_reply

_METHOD = "conversations.reception"
_TARGET = {"action", "recipient", "org"}
_TURN = {"document", "replyId"}
_SEND = _TARGET | {"operation", "text"}


def _require(condition):
    if not condition:
        raise HostFailure(400, ipc_errors.INVALID_ARGUMENT, "Check the current private reply again.", method=_METHOD)


def _hex(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


@dataclass(repr=False)
class _Turn:
    recipient: str
    org: str
    operation: str
    conversation: str = ""
    document: str = ""
    reply: str = ""
    expires: int = 0
    receipt: str | None = None
    checking: bool = False

    def matches(self, params):
        return (self.recipient == params.get("recipient") and self.org == params.get("org")
                and self.document == params.get("document") and self.reply == params.get("replyId"))


@dataclass(frozen=True, repr=False)
class _Call:
    action: str
    turn: _Turn | None = None
    prior_reply: str = ""
    prior_document: str = ""
    conversation: str = ""
    confirm: bool = False


def _checked(condition):
    if not condition:
        raise HostFailure(502, "UPSTREAM_INVALID_RESPONSE", "Cannot verify the private reply.",
                          method=_METHOD, dispatch="unknown")


def _typed_id(value, prefix):
    return isinstance(value, str) and re.fullmatch(prefix + r"\.[a-z2-7]{26}", value)


def _check_status(value):
    if value.get("phase") == "consumed":
        _checked(value.keys() == {"ok", "phase", "groupId"} and _typed_id(value["groupId"], "g"))
    else:
        _checked(value.keys() == {"ok", "phase"} and value.get("phase") in (
            "none", "pending", "approved", "revoked", "expired", "unknown",
        ))


class ReceptionView:
    def __init__(self):
        self.current: _Turn | None = None

    def begin(self, params, now):
        action = params.get("action")
        _require("receipt" not in params and _TARGET <= params.keys())
        turn = self.current
        call = _Call(action)
        if action == "send":
            _require(_hex(params.get("operation")) and isinstance(params.get("text"), str))
            fresh = _Turn(params["recipient"], params["org"], params["operation"])
            call = _Call(action, fresh)
            if params.keys() != _SEND:
                _require(params.keys() == _SEND | _TURN and turn and turn.matches(params)
                         and now < turn.expires and turn.receipt)
                call = _Call(action, fresh, turn.reply, turn.document, turn.conversation,
                             params["text"] in ("确认", "确认加入"))
                params = {**params, "receipt": turn.receipt}
            self.current = fresh
        elif action == "result":
            _require(params.keys() in (_TARGET, _TARGET | _TURN))
        else:
            _require(params.keys() == _TARGET | _TURN and turn and turn.matches(params))
            if action == "forget":
                self.current = None
            else:
                _require(action == "displayed" and now < turn.expires and not turn.checking and not turn.receipt)
                turn.checking = True
                call = _Call(action, turn)
        return encode_json(params), call

    def finish(self, call, result, now):
        try:
            return self._finish(call, result, now)
        except HostFailure:
            if self.current is call.turn:
                self.current = None
            raise

    def _finish(self, call, result, now):
        try:
            payload = loads_strict(result.body)
        except ValueError:
            payload = None
        _checked(isinstance(payload, dict) and "receipt" not in payload)
        value = payload.get("result")
        if result.status != 200 or payload.get("ok") is not True:
            if call.turn is self.current:
                self.current = None
            _checked("result" not in payload and payload.get("ok") is False)
            return relay_reply(result.status, result.headers, result.body)
        _checked(isinstance(value, dict) and value.get("ok") is True)
        if call.turn:
            _checked(call.turn is self.current)
        phase = value.get("phase")
        if phase == "invalid":
            _checked(value.keys() == {"ok", "phase"})
            if call.turn:
                self.current = None
        elif call.action == "result":
            _check_status(value)
        elif call.action == "forget":
            _checked(value == {"ok": True, "phase": "forgotten"})
        elif call.action == "displayed":
            turn = call.turn
            _checked(turn and turn.checking and not turn.receipt and turn.expires > now and phase == "displayed"
                     and value.keys() == {"ok", "phase", "receipt"} and _hex(value.get("receipt")))
            turn.receipt = value.pop("receipt")
        else:
            self._sent(call, value, now)
        headers = {k: v for k, v in result.headers.items() if k.lower() != "content-length"}
        return relay_reply(result.status, headers, encode_json(payload))

    def _sent(self, call, value, now):
        turn = call.turn
        phase = value.get("phase")
        if value == {"ok": True, "phase": "ordinary"}:
            _checked(not call.prior_reply)
            self.current = None
            return
        expected = {"ok", "phase", "conversationId", "document", "replyId", "messageId"}
        _checked(turn and expected <= value.keys() and turn.operation == value["messageId"]
                 and _hex(value["replyId"]) and value["replyId"] != turn.operation
                 and _typed_id(value["document"], "c") and _typed_id(value["conversationId"], "dc"))
        if call.prior_reply:
            _checked(call.conversation == value["conversationId"] and call.prior_document == value["document"])
        if call.confirm:
            _checked(value.keys() == expected and phase in ("pending", "unknown")
                     and call.prior_reply == value["replyId"])
            self.current = None
            return
        _checked(value.keys() == expected | {"expiresAt"} and type(value["expiresAt"]) is int
                 and value["expiresAt"] > now and value["replyId"] != call.prior_reply
                 and phase in ("prompt", "offered", "canceled", "unavailable"))
        if phase in ("prompt", "offered"):
            turn.conversation = value["conversationId"]
            turn.reply, turn.document, turn.expires = value["replyId"], value["document"], value["expiresAt"]
        else:
            self.current = None
