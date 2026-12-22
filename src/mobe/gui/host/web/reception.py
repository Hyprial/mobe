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


def _require(condition, *, relayed=False):
    if not condition:
        if relayed:
            raise HostFailure(502, "UPSTREAM_INVALID_RESPONSE", "Cannot verify the private reply.",
                              method=_METHOD, dispatch="unknown")
        raise HostFailure(400, ipc_errors.INVALID_ARGUMENT, "Check the current private reply again.", method=_METHOD)


def _hex(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


@dataclass(repr=False)
class _Turn:
    recipient: str
    org: str
    operation: str
    document: str = ""
    reply: str = ""
    expires: int = 0
    receipt: str | None = None
    checking: bool = False

    def matches(self, params):
        return (self.recipient == params.get("recipient") and self.org == params.get("org")
                and self.document == params.get("document") and self.reply == params.get("replyId"))


class ReceptionView:
    def __init__(self):
        self.current: _Turn | None = None

    def begin(self, params, now):
        action = params.get("action")
        _require("receipt" not in params)
        if action == "result":
            return encode_json(params), None
        turn = self.current
        if action == "send":
            if params.keys() != _SEND:
                _require(params.keys() == _SEND | _TURN and turn and turn.matches(params)
                         and now < turn.expires and turn.receipt)
                params = {**params, "receipt": turn.receipt}
            else:
                _require(params["text"] not in ("确认", "确认加入"))
            _require(_hex(params["operation"]))
            turn = _Turn(params["recipient"], params["org"], params["operation"])
            self.current = turn
        else:
            _require(params.keys() == _TARGET | _TURN and turn and turn.matches(params))
            if action == "forget":
                self.current = None
                turn = None
            else:
                _require(action == "displayed" and now < turn.expires and not turn.checking and not turn.receipt)
                turn.checking = True
        return encode_json(params), turn

    def finish(self, turn, result, now):
        try:
            return self._finish(turn, result, now)
        except HostFailure:
            if self.current is turn:
                self.current = None
            raise

    def _finish(self, turn, result, now):
        payload = loads_strict(result.body)
        value = payload.get("result")
        if result.status != 200 or payload.get("ok") is not True:
            if turn is self.current:
                self.current = None
            _require(value is None, relayed=True)
            return relay_reply(result.status, result.headers, result.body)
        _require(isinstance(value, dict) and value.get("ok") is True, relayed=True)
        phase = value.get("phase")
        if phase in ("prompt", "offered"):
            _require(turn and self.current is turn and not turn.checking and turn.operation == value.get("messageId")
                     and _hex(value.get("replyId")) and value["replyId"] != turn.operation
                     and isinstance(value.get("document"), str) and re.fullmatch(r"c\.[a-z2-7]{26}", value["document"])
                     and type(value.get("expiresAt")) is int and value["expiresAt"] > now, relayed=True)
            turn.reply, turn.document, turn.expires = value["replyId"], value["document"], value["expiresAt"]
        elif phase == "displayed":
            _require(turn and self.current is turn and turn.checking and turn.expires > now
                     and set(value) == {"ok", "phase", "receipt"} and _hex(value.get("receipt")), relayed=True)
            turn.receipt = value.pop("receipt")
        elif self.current is turn:
            self.current = None
        _require("receipt" not in value, relayed=True)
        headers = {k: v for k, v in result.headers.items() if k.lower() != "content-length"}
        return relay_reply(result.status, headers, encode_json(payload))
