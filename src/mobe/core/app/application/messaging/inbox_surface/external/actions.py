"""Limit the daemon's existing worker channel to the signed communication actions."""

from __future__ import annotations

from uuid import uuid4

from mobe.kernel import (
    DaemonRequestError, DirectSendKey, bound_request, is_agent_id_segment,
    is_user_id_segment, parse_agent_uri, parse_user_uri, summary_from_text,
)

from .operations import Operations
from .projection import MemberInbox
from .reminders import Reminders, identifiers

_UNKNOWN = {"status": "unknown"}


def _target(value):
    agent = parse_agent_uri(value)
    if (agent and is_agent_id_segment(agent[2])) or is_user_id_segment(parse_user_uri(value) or ""):
        return value
    raise PermissionError("A stable address is required")


def _frame(worker, call):
    incoming = call.params
    method = f"message.{call.action}"
    params = ({"to": [_target(incoming["to"])]} if call.action == "send" else {"messageId": incoming["deliveryId"]})
    if call.action != "ack":
        params["message"] = incoming["message"]
        params["summary"] = incoming.get("summary") or summary_from_text(incoming["message"])
    nonce = DirectSendKey.request_id(method, {**params, "sessionRef": worker.session_ref}, str(uuid4()))
    request = {"version": 1, "method": method, "id": nonce, "params": params}
    _, stamped = bound_request(request, worker)
    return worker.envelope(request), stamped.get("idempotencyKey")


def _answer(action, raw):
    if not isinstance(raw, dict):
        return _UNKNOWN
    if action == "send":
        deliveries = raw.get("deliveries") or []
        if len(deliveries) == 1 and deliveries[0].get("accepted") and raw.get("messageId"):
            return {"status": "accepted", "conversationId": raw["conversationId"], "messageId": raw["messageId"]}
    elif action == "reply" and raw.get("replied") and raw.get("replyMessageId"):
        return {"status": "replied", "replyMessageId": raw["replyMessageId"], "messageId": raw["messageId"]}
    elif action == "ack" and raw.get("acknowledged"):
        return {"status": "acknowledged", "messageId": raw["messageId"]}
    return _UNKNOWN


class MemberCalls:
    def __init__(self, app, binding, launch, worker, *, require_live):
        self.require_live = require_live
        self.app, self.binding, self.worker = app, binding, worker
        self._require_member()
        self.view = MemberInbox(app, worker.actor, worker.session_ref)
        scope, caller = identifiers(binding)
        self.ops = Operations(app.state_dir, scope, caller)
        self.reminders = Reminders(app, binding, launch)

    def _require_member(self):
        self.require_live()
        app, binding, worker = self.app, self.binding, self.worker
        record = app.agents.get(worker.actor)
        if (not record or binding.agent != worker.actor or record.uri != binding.agent
                or str(record.entity_token) != binding.entity
                or (app.owner, app.node_id) != (binding.owner, binding.device)
                or worker.daemon_epoch != app.epoch
                or app._worker_session_ref(worker.actor) != worker.session_ref):
            raise PermissionError("Member no longer current")
        app._fence_live_principal_session(worker.actor, {"sessionRef": worker.session_ref})

    def needs_hint(self, deliveries):
        def check(rows):
            return any(row.message_id in deliveries and self.view.project(row) is not None
                       and self.reminders.status(row.message_id)["status"] == "available"
                       for row in rows)

        self._require_member()
        return self.view._read(check)

    def __call__(self, call):
        self._require_member()
        params = call.params
        if call.action == "list":
            page = self.view.page(params.get("cursor"))
            for row in page["deliveries"]:
                row["reminder"] = self.reminders.status(row["deliveryId"])
            return page
        if call.action == "preview":
            return self.view.preview(params["deliveryId"])
        if call.action == "result":
            return self._result(params["operation"])
        if call.action in {"wake", "acceptance"}:
            self.view.preview(params["deliveryId"])
            return self.reminders.apply(call, self._require_member)
        if call.action not in {"send", "reply", "ack"}:
            raise PermissionError("Unsupported action")
        if call.action != "send" and not self.ops.record(call.operation):
            self.view.preview(params["deliveryId"])
        frame, key = _frame(self.worker, call)
        if not self.ops.begin(call, key):
            return self._result(call.operation)
        self._require_member()
        try:
            raw = self.app.dispatch_worker_relay(frame)
        except DaemonRequestError:
            raise
        except (OSError, RuntimeError):
            return _UNKNOWN
        answer = _answer(call.action, raw)
        self.ops.finish(call.operation, answer)
        return answer

    def _result(self, operation):
        saved = self.ops.record(operation)
        if not saved:
            return _UNKNOWN
        if saved["status"]:
            return self.ops.answer(saved)
        if saved["action"] != "send" or not saved["business_key"]:
            return _UNKNOWN
        answer = self.app.handle(
            "message.send.key_lookup",
            {"actor": self.worker.actor, "sessionRef": self.worker.session_ref,
             "operationKey": saved["business_key"]}, _trusted_message_origin="worker",
        )
        if answer.get("status") == "accepted" and answer.get("commandId") == saved["business_key"]:
            return {"status": "accepted", "conversationId": answer["conversationId"], "messageId": answer["messageId"]}
        return _UNKNOWN
