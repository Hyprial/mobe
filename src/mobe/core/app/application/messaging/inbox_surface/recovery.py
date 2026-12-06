"""Operator projection and CAS authorization; the inbox owns all delivery state."""

import os

from mobe.kernel import DaemonRequestError, ipc_errors, parse_agent_uri, process_parent_pid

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


def _operator(app, params, origin):
    """Admit local operator IPC, not a relay, session or descendant of a managed process."""
    if origin != "ipc" or any(key in params for key in ("actor", "sessionRef", "onBehalfOf")):
        return False
    operator, pid = app._identity_binding_operator(params, trusted_message_origin=origin)
    if not operator or pid is None or pid <= 1:
        return False
    connector = getattr(app, "_member_terminal_connector", None)
    try:
        if connector is not None and connector.owns_peer(pid):
            return False
    except DaemonRequestError:
        return False
    sessions = {row.process_pid for row in app.desired_state.load().interactive_sessions}
    visited = set()
    for _ in range(64):
        if pid in visited or pid == os.getpid() or (pid in sessions and app._interactive_identity_binding_peer(pid)):
            return False
        visited.add(pid)
        pid = process_parent_pid(pid)
        if pid is None:
            return False
        if pid <= 1:
            return True
    return False


class _MemberDeliveryRecoveryMixin:
    def _project_member_deliveries(self, params, origin, result):
        if (result["view"] != "inbox" or origin != "ipc" or not _local_actor(self, result["actor"])
                or not _operator(self, params, origin)):
            return result
        rows = self._inbox.member_deliveries(result["actor"], after=params.get("deliveryAfter", 0), limit=_PAGE + 1)
        result["memberDeliveries"] = [{k: row[k] for k in _PUBLIC_FIELDS} for row in rows[:_PAGE]]
        if len(rows) > _PAGE:
            result["nextDeliveryAfter"] = rows[_PAGE - 1]["seq"]
        return result

    def _admit_member_delivery_retry(self, params, origin):
        if not _operator(self, params, origin):
            raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "Delivery retry requires local operator IPC.")

    def _ipc_member_delivery_retry(self, params):
        actor = params["recipient"]
        if not _local_actor(self, actor):
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Use the local actor URI from the inbox result.")
        decision = self._inbox.retry_member_delivery(actor, params["member"], params["deliveryId"], params["expectedAttempt"])
        if not decision["authorized"]:
            reason = decision["reason"]
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, _REFUSALS[reason], {"reason": reason})
        return {"ok": True, "authorized": True}
