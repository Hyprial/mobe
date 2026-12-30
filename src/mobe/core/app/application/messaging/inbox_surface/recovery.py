"""Operator projection and CAS authorization; the inbox owns all delivery state."""

from mobe.kernel import DaemonRequestError, ipc_errors, parse_agent_uri

_PAGE = 50
_PUBLIC_FIELDS = ("member", "deliveryId", "attempt", "state")
_REFUSALS = {
    "not_found": "No matching delivery for this actor, member and delivery ID.",
    "attempt_mismatch": "The attempt has changed; inspect the inbox again.",
    "not_unknown": "Only an unknown attempt can be retried.",
    "not_pending": "The original delivery is no longer wholly pending; retry could duplicate settled inputs.",
}


def _local_actor(app, actor):
    parsed = parse_agent_uri(actor)
    return parsed is not None and parsed[:2] == (app.owner, app.node_id)


class _MemberDeliveryRecoveryMixin:
    def _project_member_deliveries(self, params, origin, result):
        if result["view"] != "inbox" or origin != "ipc" or not _local_actor(self, result["actor"]):
            return result
        rows = self._inbox.member_deliveries(result["actor"], after=params.get("deliveryAfter", 0), limit=_PAGE + 1)
        result["memberDeliveries"] = [{k: row[k] for k in _PUBLIC_FIELDS} for row in rows[:_PAGE]]
        if len(rows) > _PAGE:
            result["nextDeliveryAfter"] = rows[_PAGE - 1]["seq"]
        return result

    def admit_member_delivery_retry(self, params, origin):
        ipc_errors.require_local_operator(origin, "Delivery retry requires local operator IPC.")

    def retry_delivery_to_member(self, params):
        from mobe.core.app.application.actors.communications import (
            DispatchBusy, attempt_window, dispatch_window, session_allowed,
        )

        actor = params["recipient"]
        if not _local_actor(self, actor):
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Use the local actor URI from the inbox result.")
        member = params["member"]
        delivery_id, expected = params["deliveryId"], params["expectedAttempt"]
        try:
            with attempt_window(actor, member, delivery_id, expected), dispatch_window(actor, member):
                if not session_allowed(self, member, recipient=actor):
                    raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Check the member handover first.")
                decision = self._inbox.retry_member_delivery(actor, member, delivery_id, expected)
        except DispatchBusy:
            raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Check the current attempt first.") from None
        if not decision["authorized"]:
            reason = decision["reason"]
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, _REFUSALS[reason], {"reason": reason})
        return {"ok": True, "authorized": True}
