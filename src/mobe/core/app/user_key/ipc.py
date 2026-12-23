"""userKey IPC declarations and operator-only U1 composition.

Decision (#1637, owner 2026-12-21, d-agent-acts-as-user): every ``ipc`` caller
is the operator, Agent sessions included, and identity params do not change
that.  The daemon's own calls (``daemon`` or no origin) stay internal; any
other origin is refused with LOCAL_OPERATOR_REQUIRED before the signer sees it.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path

from mobe.kernel import (
    canonical_user_uri,
    IdempotencySpec,
    ipc_errors,
    machine_identity,
    MachineIdentity,
    MethodError,
    MethodSpec,
)
from mobe.identity import IdentityRecordError, UserKey, read_onboarding_identity
from .policy import Caller
from .service import Signer

METHODS = frozenset({"userKey.sign", "userKey.status", "userKey.rotate", "userKey.revoke", "userKey.renew"})


def compose(app, *, machine_reading: MachineIdentity | None = None) -> Signer:
    sub = uid = ""
    try:
        identity, _, subject = read_onboarding_identity(Path(app.mobe_home))
        if identity.owner == app.owner and subject is not None:
            sub, uid = subject.user_id, subject.device_uid
    except (IdentityRecordError, OSError, ValueError, TypeError, AttributeError):
        pass
    current_identity = machine_reading if machine_reading is not None else machine_identity()
    store = UserKey.Store(state_dir=app.state_dir, owner=app.owner, subject=sub,
                          device_uid=uid, identity=current_identity)
    # Local verification does not activate production. No settings/IPC field
    # can inject an issuer, trust source or signing activation.
    app._user_key_signer = Signer(store)
    return app._user_key_signer


def signer_for(app) -> Signer:
    signer = getattr(app, "_user_key_signer", None)
    current = machine_identity()
    if signer is None:
        return compose(app, machine_reading=current)
    store = getattr(signer, "store", None)
    if store is not None and current.status != "unreadable" and current.fingerprint != store.fingerprint:
        return compose(app, machine_reading=current)
    return signer


def preauthorize(method, app, params, *, trusted_message_origin=None):
    """Refuse a relayed origin before schema validation; JSON cannot set origin."""
    if trusted_message_origin in (None, "ipc", "daemon"):
        return
    peer_pid = getattr(getattr(app, "_ipc_peer", None), "pid", None)
    caller = Caller("worker" if trusted_message_origin == "worker" else "session", "unverified", frozenset(), pid=peer_pid)
    signer_for(app).refuse(method, caller, ipc_errors.LOCAL_OPERATOR_REQUIRED)


def handle(method, app, params, *, trusted_message_origin=None):
    preauthorize(method, app, params, trusted_message_origin=trusted_message_origin)
    signer = signer_for(app)
    operator = trusted_message_origin == "ipc"
    caller = Caller("operator" if operator else "daemon",
        canonical_user_uri(app.owner) if operator else "daemon", frozenset(),
                    pid=getattr(getattr(app, "_ipc_peer", None), "pid", None))
    if method == "userKey.status":
        if not signer.store.subject or not signer.store.device_uid:
            return {"keyId": None, "publicKey": None, "state": "unavailable",
                    "bindingExp": None, "revocationSeq": None}
        return signer.status()
    if method in {"userKey.rotate", "userKey.revoke", "userKey.renew"}:
        if not operator:
            signer.refuse(method, caller, ipc_errors.CALLER_NOT_AUTHORIZED)
        # These require U2 issuance, publication and revocation. No destructive
        # local pretend-success or rotation before a trusted replacement exists.
        signer.refuse(method, caller, ipc_errors.USER_KEY_UNBOUND)
    return {"envelope": signer.sign(params["purpose"], params["payload"], caller)}


_ERRORS = tuple(MethodError(code=code, description=description) for code, description in (
    (ipc_errors.CALLER_NOT_AUTHORIZED, "The purpose or lifecycle operation is not open to this caller."),
    (ipc_errors.LOCAL_OPERATOR_REQUIRED, "The request did not arrive over this home's local IPC socket."),
    (ipc_errors.USER_KEY_ABSENT, "No local user key."),
    (ipc_errors.USER_KEY_UNBOUND, "Trusted signing or lifecycle prerequisite unavailable."),
    (ipc_errors.USER_KEY_BINDING_EXPIRED, "Verified binding freshness expired."),
    (ipc_errors.USER_KEY_QUARANTINED, "Copied identity or unsafe local storage."),
    (ipc_errors.PURPOSE_UNKNOWN, "Purpose not in the closed registry."),
    (ipc_errors.PAYLOAD_INVALID, "Payload does not match the purpose schema."),
    (ipc_errors.RATE_LIMITED, "Caller-purpose rate limit reached."),
    (ipc_errors.INVALID_ARGUMENT, "IPC parameters do not match the declared schema."),
))

_STATUS = {"type": "object", "properties": {
    "keyId": {"type": ["string", "null"]}, "publicKey": {"type": ["string", "null"]},
    "state": {"enum": ["absent", "unavailable", "unbound", "bound", "quarantined", "retired"]},
    "bindingExp": {"type": ["number", "null"]}, "revocationSeq": {"type": ["integer", "null"]},
}, "required": ["keyId", "publicKey", "state", "bindingExp", "revocationSeq"], "additionalProperties": False}


def _spec(method):
    properties = {}
    required = []
    if method == "userKey.sign":
        properties = {"purpose": {"type": "string", "maxLength": 128}, "payload": {"type": "object"},
                      "actor": {"type": "string"}, "sessionRef": {"type": "string"}}
        required = ["purpose", "payload"]
    elif method == "userKey.revoke":
        properties = {"deviceUid": {"type": "string", "minLength": 1, "maxLength": 128}}
        required = ["deviceUid"]
    return MethodSpec(
        name=method, owner="daemon.user-key",
        params_schema={"type": "object", "properties": properties,
                       "required": required, "additionalProperties": False},
        result_schema=_STATUS if method == "userKey.status" else {"type": "object", "properties": {
            "envelope": {"type": "object"}}, "required": ["envelope"], "additionalProperties": False},
        errors=_ERRORS, mode="unary", mutates=method != "userKey.status",
        retry="safe" if method == "userKey.status" else "never",
        audience=("local-operator",), http_exposed=False, confirmation="none",
        idempotency=IdempotencySpec(mode="safe" if method == "userKey.status" else "never",
                                   scope="local-user-key"))


USER_KEY_BINDINGS = tuple((_spec(method), partial(handle, method)) for method in sorted(METHODS))
