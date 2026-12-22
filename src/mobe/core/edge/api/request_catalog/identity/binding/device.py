"""Local operator IPC admission for an exact signed owner device event."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Any

from mobe.core.edge.api.ports import IdentityPort
from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ...daemon.declared import outcome_unknown_error

DEVICE_OUTCOME_UNKNOWN_ERROR = outcome_unknown_error(
    "the device write may or may not be saved; read device state before writing again"
)


def _object(properties, *, optional=()):
    return {"type": "object", "properties": properties, "required": sorted(properties.keys() - optional), "additionalProperties": False}


_TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
_DEVICE = {"type": "string", "pattern": "^d\\.[0-9a-f]{32}$"}
_GENERATION = {"type": "integer", "minimum": 1, "maximum": 9007199254740991}
_EVENT = _object({
    **dict.fromkeys(("authority", "issuer", "device", "keyId", "publicKey", "purpose", "signature"), _TEXT),
    "state": {"enum": ["active", "revoked"]}, "generation": _GENERATION,
})

_STATE = {"device": _TEXT, "state": {"enum": ["absent", "active", "revoked", "conflict"]},
          "scope": {"const": "local"}, "loginGeneration": _GENERATION}


def _spec(name, mutates, parameters, result=_STATE, *, optional=()):
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=name, owner="daemon.identity", mode="unary", mutates=mutates,
        retry=retry, confirmation="none", audience=("local-operator",), http_exposed=False,
        idempotency=IdempotencySpec(mode=retry, scope="owner-home-device"),
        params_schema=_object(parameters, optional=optional),
        result_schema=_object(result),
        errors=(
            *(MethodError(code=code, description=message) for code, message in (
                (ipc_errors.CALLER_NOT_AUTHORIZED, "A current bound owner login is required."),
                (ipc_errors.LOCAL_OPERATOR_REQUIRED, "The request did not arrive over this home's local IPC socket."),
                (ipc_errors.INVALID_ARGUMENT, "The signed device event or its subject is invalid."),
                (ipc_errors.DAEMON_UNAVAILABLE, "The owner-home device history could not be confirmed."),
            )),
            *((DEVICE_OUTCOME_UNKNOWN_ERROR,) if mutates and name in {"user.device.approve", "user.device.registerLocal"} else ()),
        ),
    )


APPROVE_DEVICE = _spec("user.device.approve", True, {"event": _EVENT, "loginGeneration": _GENERATION})
REGISTER_LOCAL_DEVICE = _spec("user.device.registerLocal", True, {
    "device": _DEVICE,
    "keyId": _TEXT, "generation": _GENERATION, "state": {"enum": ["active", "revoked"]},
    "loginGeneration": _GENERATION,
}, {**_STATE, "event": _EVENT})
DEVICE_STATUS = _spec("user.device.status", False, {"device": _DEVICE}, {
    **_STATE, "historyVerification": {"enum": ["approval-required", "pairing-required", "local-pairing-recorded"]},
})

_PROOF = _object({"device": _DEVICE, "keyId": _TEXT, "signature": _TEXT})
_ORIGIN = {
    "purpose": {"const": "mobe-user-cell-pairing-v1"}, "authority": _TEXT, "issuer": _TEXT,
    "initialDevice": _DEVICE, "roster": {"type": "array", "items": _EVENT, "minItems": 1}, "proof": _PROOF,
}
_FINGERPRINT = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_PROPOSAL = {"record": _object(_ORIGIN), "fingerprint": _FINGERPRINT}
_CONFIRMED = {"record": _object({**_ORIGIN, "confirmation": _PROOF}), "fingerprint": _FINGERPRINT}


def _pair(
    action: str,
    app: IdentityPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.owner_device_pairing(action, params)


PAIRING_BINDINGS = tuple(
    (_spec(f"user.device.pairing.{action}", action != "propose", {**params, "loginGeneration": _GENERATION}, result),
     partial(_pair, action))
    for action, params, result in (
        ("propose", {"device": _DEVICE, "keyId": _TEXT}, _PROPOSAL),
        ("confirm", _PROPOSAL, _CONFIRMED),
        ("join", _CONFIRMED, _CONFIRMED),
    )
)

_NAME = {"type": "string", "minLength": 1, "maxLength": 128,
         "description": "Configured name, using Unicode letters, numbers, underscore, hyphen, and periods after the first character."}
_SELECTION = _object({"device": _DEVICE, "epoch": _GENERATION, "adapter": _NAME, "route": _NAME})
_CHOICE = {"adapter": _NAME, "route": _NAME, "expectRevision": _GENERATION,
           "loginGeneration": _GENERATION, "fingerprint": _FINGERPRINT}
_APPROVALS = {"type": "object", "propertyNames": _DEVICE, "additionalProperties": _PROOF}


def _receiver(
    action: str,
    app: IdentityPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.owner_device_receiver(action, params)


RECEIVER_BINDINGS = (
    (_spec("user.device.receiver.vote", True, _CHOICE,
           {"selection": _SELECTION, "expectRevision": _GENERATION, "approval": _PROOF}), partial(_receiver, "vote")),
    (_spec("user.device.receiver.select", True, {**_CHOICE, "approvals": _APPROVALS},
           {"selection": _SELECTION, "revision": _GENERATION}, optional=("approvals",)), partial(_receiver, "select")),
)


def admit(
    app: IdentityPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> None:
    app.admit_owner_device(params, trusted_message_origin)


def handle(
    app: IdentityPort,
    params: Mapping[str, Any],
    *,
    mutates: bool,
    trusted_message_origin: str | None = None,
) -> Any:
    return app.local_owner_device_state(params, refresh_after_write=mutates)
