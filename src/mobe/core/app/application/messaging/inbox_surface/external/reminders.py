"""One signed reminder permit. Only a matching signed receipt may close its attempt."""

from hashlib import sha256
import json

from mobe.core.domain.messaging.interface import HostAttempt
from mobe.core.runtime.ports import external_wire

PROMPT = external_wire.PROMPT


def _key(*values):
    return sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def identifiers(binding):
    scope = _key(binding.owner, binding.device, binding.agent, binding.member)
    caller = _key(scope, binding.entity, binding.version, binding.route.target,
                  binding.route.authorization, binding.public_key.hex())
    return scope, caller


class Reminders:
    def __init__(self, app, binding, launch):
        self.app, self.launch, self.binding = app, launch, binding
        self.scope, self.caller = identifiers(binding)

    def _attempt(self, delivery):
        return self.app._inbox.host_attempt(self.binding.agent, self.binding.member, delivery)

    def _host(self, operation):
        return HostAttempt(self.binding.route.target, self.binding.version, self.caller, f"{self.scope}.{operation}")

    def status(self, delivery):
        row = self._attempt(delivery)
        if not row:
            if self.app._inbox.has_fetched(delivery) or self.app._inbox.member_delivery(
                self.binding.agent, self.binding.member, delivery,
            ):
                return {"status": "unavailable"}
            return {"status": "available"}
        operation = row.host.operation.removeprefix(self.scope + ".")
        if row.host != self._host(operation):
            return {"status": "unavailable"}
        state = "accepted" if row.state == "confirmed" else row.state
        return {"status": state, "operation": operation}

    def apply(self, call, require_live):
        params = call.params
        delivery, op = params["deliveryId"], call.operation
        inbox = self.app._inbox
        actor, member = self.binding.agent, self.binding.member
        host = self._host(op)
        current = self._attempt(delivery)
        if current and current.host != self._host(current.host.operation.removeprefix(self.scope + ".")):
            raise PermissionError("Wrong binding")
        if call.action == "acceptance":
            if not current or current.host != host:
                raise PermissionError("No matching attempt")
            require_live()
            if params["status"] == "accepted" and not inbox.confirm_member_delivery(
                actor, member, current.launch_id, delivery, current.attempt, _key(params["receipt"]), host=host,
            ):
                raise PermissionError("Invalid acceptance receipt")
            return self.status(delivery)
        if current and (current.state != "retry_authorized" or current.host == host):
            return self.status(delivery)
        if not current and not any(row.message_id == delivery for row in self.app._admitted_for_consumer(actor)):
            raise PermissionError("Cannot submit reminder")
        require_live()
        won = inbox.reserve_member_delivery(
            actor, member, self.launch, delivery, (delivery,), host=host,
            expected_attempt=current.attempt if current else 0,
        )
        if not won["reserved"]:
            if self._attempt(delivery):
                return self.status(delivery)
            raise PermissionError("Cannot submit reminder")
        return {"status": "submit", "operation": op, "prompt": PROMPT}
