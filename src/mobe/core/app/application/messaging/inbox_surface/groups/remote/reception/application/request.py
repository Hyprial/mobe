"""Operator-only projection of the verified private turn and its status.

The GUI host presents an opaque, local receipt for a reply it displayed.
A lookup identifies the original request from this device. It never sends a
message or starts another request. Missing evidence does not authorize a
fallback from an attempted reception turn to ordinary delivery.
"""

import json
import sqlite3
from time import monotonic

from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.kernel import DaemonRequestError, ipc_errors

from .... import requests
from ....delivery import _log
from ... import seats
from .. import client, dialog, grammar
from ..dialog import require

_METHOD = "conversations.reception"
_COMMON = frozenset({"org", "recipient", "action", "from", "actor"})
_TURN = {"document", "replyId"}
_SEND = {"operation", "text"}


def _latest(app, caller, org, recipient, params):
    identity = client.operator_binding(app, caller)
    require(identity)
    if not (app.state_dir / "group-admission.sqlite3").is_file():
        return None
    user, generation = identity
    slot = dialog.slot(dict(user=user, agent=recipient, conversation=client.conversation(user, recipient)))
    with client.store(app) as db:
        rows = db.execute("""SELECT profile, reply FROM reception_outgoing WHERE slot=?
                          AND phase IN ('submitting','unknown','pending','verified') ORDER BY rowid DESC""", (slot,))
        for row in rows:
            profile = json.loads(row["profile"])
            bound = profile["binding"]
            if (bound["org"] == org and bound["device"] == app.node_id and bound["generation"] == generation
                    and ("replyId" not in params or (params["replyId"] == row["reply"]
                         and params["document"] == profile["records"][0]["cell"]))):
                return row["reply"]
    return None


def _turn(link, params):
    action, reply, document = params["action"], params.get("replyId"), params.get("document")
    if action == "displayed":
        return dict(phase="displayed", receipt=link.displayed(document, reply))
    if action == "forget":
        link.forget(reply, document)
        return {"phase": "forgotten"}
    text, op, receipt = params["text"], params["operation"], params.get("receipt")
    if receipt:
        with client.store(link.app) as db:
            row, context = client._pending(db, link.bound, "receipt", receipt)
            require(row["reply"] == reply and context["records"][-1]["cell"] == document)
        if text in grammar.CONFIRM:
            return link.confirm(text, op, receipt)
    return link.talk(text, op, receipt)


def _handle(app, caller, params):
    args = params.keys() - _COMMON
    action, org, agent = params["action"], params["org"], params["recipient"]
    if action == "result":
        require(not args or args == _TURN)
        reply = _latest(app, caller, org, agent, params)
        if reply is None:
            return {"phase": "none"}
        return client.Connection(app, caller, org, agent).result(reply)
    first = action == "send" and args == _SEND
    if first:
        try:
            kind, _ = grammar.parse(params["text"])
        except PermissionError:
            return {"phase": "ordinary"}
        if kind not in ("prompt", "title"):
            return {"phase": "ordinary"}
    else:
        require((action in ("displayed", "forget") and args == _TURN)
                or (action == "send" and args == _SEND | _TURN | {"receipt"}))
    try:
        link = client.Connection(app, caller, org, agent)
    except PermissionError:
        if first:
            return {"phase": "ordinary"}
        raise
    return _turn(link, params)


def handle_reception_request(app, params, trusted_origin):
    caller = app._history_caller(_METHOD, params, trusted_origin)
    if (trusted_origin != "ipc" or caller.via != "operator" or caller.on_behalf_of is not None
            or caller.sender != caller.subject or "sessionRef" in params or "onBehalfOf" in params):
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "requires the original local operator")
    start = monotonic()
    stage = params["action"]
    phase = "unknown"
    try:
        result = _handle(app, caller, params)
        phase = result["phase"]
        return {"ok": True, **result}
    except PermissionError:
        phase = "invalid"
        return {"ok": True, "phase": phase}
    except RecordUnavailable as error:
        raise requests.write_refused(error, ipc_errors.DaemonUnavailableError(
            "cannot verify the private conversation now",
        )) from None
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError, RuntimeError):
        raise ipc_errors.DaemonUnavailableError("cannot verify the private conversation now") from None
    finally:
        _log(app, "info", "group.reception", stage=stage, phase=phase,
             elapsed_ms=round((monotonic() - start) * 1000),
             operation=seats._digest([params.get("operation"), params.get("replyId")])[:12])
