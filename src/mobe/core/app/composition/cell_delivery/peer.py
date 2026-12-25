"""Address one receiving device, retaining the original operation across retries."""

import json
import logging
from dataclasses import asdict, replace

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.kinds.user.interface import (
    OutboundAttempts,
    ReceivingDevice,
    operation_identity,
)
from mobe.core.domain.cells.kinds.user.interface import sign_device_proof as sign
from mobe.core.domain.cells.kinds.user.interface import verify_device_proof as verify
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
from mobe.core.runtime.ports.interface import (
    HandoffError,
    UserDeliveryRequest,
    UserDeliveryResult,
)
from mobe.identity import normalize_issuer, read_device_record
from mobe.kernel import ipc_errors, message_limits

from .owner import local_signing_identity

_PURPOSE = "mobe-user-delivery-receipt-v1"

_logger = logging.getLogger(__name__)


def _key(keys, owner, device):
    return f"{keys.prefix}/user-device/{keys.encode_identity(owner)}/{keys.encode_identity(device)}"


def _header(owner, device, request_proof, reply):
    return {
        "purpose": _PURPOSE,
        "authority": owner,
        "device": device,
        "requestProof": request_proof,
        "result": reply,
    }


def _request_header(cell, action, destination, original, request):
    return {
        "purpose": "mobe-user-delivery-request-v1",
        "cell": cell.cell_id,
        "authority": cell.authority,
        "issuer": cell.params["user.issuer"],
        "action": action,
        "destination": destination,
        "original": original,
        "request": asdict(request),
    }


def _verify_request(cell, registry, device, frame, request):
    proof = frame["proof"]
    signer = proof["device"]
    destination = frame["destination"]
    if (
        destination["device"] != device
        or request.owner != cell.authority
        or registry.state(signer) != "active"
        or not cell.has_member(signer)
    ):
        raise HandoffError("request does not match the admitted devices or owner")
    verify(
        registry,
        signer,
        proof,
        _request_header(cell, frame["action"], destination, frame["original"], request),
    )


class SelectedDeviceEndpoint:
    def __init__(self, session, keys, service, *, local_confirmations=False):
        self.local_confirmations = local_confirmations
        self.service = service
        owner = service.receiver.registry.identity.authority
        self.key = _key(keys, owner, service.receiver.device)
        self.registration = session.declare_query_handler(self.key, self._answer)

    def _answer(self, selector, payload):
        if not payload:
            return
        try:
            frame = json.loads(payload)
            request = UserDeliveryRequest(**frame["request"])
            found = message_limits.user_delivery_overflow(request)
            if found is not None:
                _logger.warning(
                    "user_delivery.frame_refused field=%s size=%d limit=%d", found.field, found.size, found.limit
                )
                return
            action = frame["action"]
            receiver = self.service.receiver
            cell = self.service._cell()
            if self.local_confirmations and frame["proof"]["device"] != receiver.device:
                return
            _verify_request(cell, receiver.registry, receiver.device, frame, request)
            if action == "push":
                policy = ReceivingDevice.from_cell(cell)
                if (
                    policy is None
                    or policy.document() != frame["destination"]
                    or frame["original"] != frame["destination"]
                ):
                    return
                result = (self.service.deliver_confirmed(request, destination=frame["destination"])
                          if self.local_confirmations else receiver.deliver(cell, request))
            elif action == "receipt":
                original = (
                    frame["original"]
                    if frame["original"] == frame["destination"]
                    else None
                )
                result = self.service.receipt(request, original=original)
            else:
                return
            reply = asdict(result)
            header = _header(request.owner, receiver.device, frame["proof"], reply)
            proof = sign(
                receiver.registry, receiver.device, self.service._key(), header
            )
            yield self.key, json.dumps({"reply": reply, "proof": proof}).encode()
        except (TypeError, ValueError, KeyError, RecursionError):
            return

    def close(self):
        self.registration.close()


class SelectedDeviceSender:
    def __init__(self, session, keys, attempts, signing_identity, *, timeout=3.0):
        self.session = session
        self.keys = keys
        self.attempts = attempts
        self.signing_identity = signing_identity
        self.timeout = timeout

    def deliver(
        self, cell, registry, request: UserDeliveryRequest, *, local_confirmations=False, receipt_only=False
    ) -> UserDeliveryResult:
        policy = ReceivingDevice.from_cell(cell)
        if (
            policy is None
            or cell.retired
            or registry.identity.authority != request.owner
            or cell.authority != request.owner
            or not registry.identity.home_bound
            or cell.params["user.issuer"] != registry.identity.issuer
            or registry.state(policy.device) != "active"
        ):
            raise HandoffError("no admitted receiving device for this owner")
        operation, fingerprint = operation_identity(request)
        device, signing_key = self.signing_identity(registry)
        if (
            not cell.has_member(device)
            or registry.state(device) != "active"
            or registry.signing_key(device, signing_key[0]) != signing_key[1]
        ):
            raise HandoffError("request signer is not an active owner device")
        if receipt_only:
            first = False
            original, stored = self.attempts.lookup(operation, fingerprint)
            if original is None:
                raise HandoffError("unknown outgoing operation")
        else:
            first, original, stored = self.attempts.reserve(operation, fingerprint, policy.document())
        if stored:
            return replace(UserDeliveryResult(**stored), duplicate=True)
        destinations = [("push" if first else "receipt", original)]
        if not first and original["device"] != policy.device:
            destinations.append(("receipt", policy.document()))
        for action, destination in destinations:
            if local_confirmations and destination["device"] != device:
                continue
            proof = sign(
                registry,
                device,
                signing_key,
                _request_header(cell, action, destination, original, request),
            )
            result = self._query(
                action, destination, original, registry, request, proof
            )
            if result is not None and (result.accepted or result.definitely_not_sent):
                return UserDeliveryResult(
                    **self.attempts.settle(operation, fingerprint, asdict(result))
                )
        return UserDeliveryResult(
            request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN
        )

    def _query(self, action, destination, original, registry, request, proof):
        key = _key(self.keys, request.owner, destination["device"])
        body = {
            "action": action,
            "request": asdict(request),
            "destination": destination,
            "original": original,
            "proof": proof,
        }
        try:
            samples = self.session.query(
                key, json.dumps(body).encode(), timeout=self.timeout, all_replies=True
            )
        except (ConnectionError, TimeoutError):
            return None
        for sample in samples:
            try:
                frame = json.loads(sample.payload)
                reply = frame["reply"]
                verify(
                    registry,
                    destination["device"],
                    frame["proof"],
                    _header(request.owner, destination["device"], proof, reply),
                )
                result = UserDeliveryResult(**reply)
                if result.message_id == request.message_id:
                    return result
            except (TypeError, KeyError, ValueError, RecursionError):
                continue
        return None


def signed_sender_scope(app):
    device = read_device_record(app.mobe_home)
    if device is None or not device.device_uid or device.owner != app.owner or not app.user_id or not app.user_issuer:
        raise HandoffError("serving device identity is unavailable")
    return "user:u." + app.user_id, normalize_issuer(app.user_issuer), "d." + device.device_uid


def compose_outbound_attempts(app, *, scope=None):
    return OutboundAttempts(
        SqliteDeliveryRows(app.state_dir / "user-push-attempts.sqlite3", OutboundAttempts.tables), scope=scope,
    )


def compose_selected_sender(app, session, keys):
    def signing_identity(registry):
        runtime = cell_runtime(app)
        if runtime is None or runtime.identity != registry.identity:
            raise HandoffError("sender does not serve this User Cell")
        return local_signing_identity(app)

    return SelectedDeviceSender(
        session,
        keys,
        compose_outbound_attempts(app, scope=signed_sender_scope(app)),
        signing_identity,
    )
