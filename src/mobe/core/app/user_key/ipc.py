"""userKey IPC declarations and operator-only U1 composition.

Decision (#1637, owner 2026-12-21, d-agent-acts-as-user): every ``ipc`` caller
is the operator, Agent sessions included, and identity params do not change
that.  The daemon's own calls (``daemon`` or no origin) stay internal; any
other origin is refused with LOCAL_OPERATOR_REQUIRED before the signer sees it.

Decision (#1854, 2026-12-22): a signer is kept only when the account and the
device uid were read. Otherwise it serves one call, which refuses to sign without
touching key, lock or audit files (#1990), and the next call reads the records
again; no daemon restart is needed.

Decision (#1854 round 2, 2026-12-23): before the store marks a record
quarantined it reads the account and device record again (``current``). If they
are now incomplete or name another device, the snapshot is stale: the store
refuses, leaves the key's state, and this signer is forgotten if it is still the cached
one. A signer is cached only when none is, or in place of the one it refreshes,
so a late result never replaces a newer one and a refresh that cannot read the
account keeps the old one. Forgetting a signer also advances an epoch: a signer
whose records were read before that is not cached. The rate count and the signing lock belong to the daemon generation
(``app``), not to one signer, so short-lived signers count too.
"""
from __future__ import annotations

from functools import partial
import logging
from pathlib import Path
import threading
from time import monotonic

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
from .policy import Caller, RateLimiter
from .service import Signer

METHODS = frozenset({"userKey.sign", "userKey.status", "userKey.rotate", "userKey.revoke", "userKey.renew"})
_LOG = logging.getLogger(__name__)
_REVOCATION_LOCK_BUDGET = 5.0


def _apply_cached_revocations(store: UserKey.Store, issuer: str) -> None:
    from .issuer.state import IssuerState

    try:
        state = IssuerState(state_dir=store.state_dir, owner=store.owner, subject=store.subject, issuer=issuer)
    except UserKey.Error:
        return
    revoked = state.recovery_revocations()
    if not revoked:
        return
    deadline = monotonic() + _REVOCATION_LOCK_BUDGET
    try:
        store.apply_revocations(revoked, lock_timeout=_REVOCATION_LOCK_BUDGET)
    except UserKey.Error as error:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise
        try:
            pending = store.current_revocation_pending(revoked, lock_timeout=remaining)
        except UserKey.Error:
            raise error from None
        if pending or monotonic() >= deadline:
            raise
        _LOG.warning("User signing key recovery cleanup deferred")


_GUARD = threading.Lock()


def _identity(app) -> tuple[str, str, str] | None:
    """This device's (subject, device uid, issuer) as the records say now; ``None`` unless the first two are known."""
    try:
        identity, _, subject = read_onboarding_identity(Path(app.mobe_home))
        if identity.owner == app.owner and subject is not None and subject.user_id and subject.device_uid:
            return subject.user_id, subject.device_uid, subject.issuer
    except (IdentityRecordError, OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def _shared(app) -> tuple[RateLimiter, threading.RLock]:
    with _GUARD:
        if getattr(app, "_user_key_shared", None) is None:
            app._user_key_shared = (RateLimiter(), threading.RLock())
        return app._user_key_shared


def _forget(app, signer) -> None:
    with _GUARD:
        app._user_key_epoch = getattr(app, "_user_key_epoch", 0) + 1
        if getattr(app, "_user_key_signer", None) is signer:
            app._user_key_signer = None


def compose(app, *, machine_reading: MachineIdentity | None = None, replacing: Signer | None = None) -> Signer:
    """Build this device's signer; keep it on ``app`` only with a complete account, if none or ``replacing`` is kept."""
    epoch = getattr(app, "_user_key_epoch", 0)
    found = _identity(app)
    sub, uid, issuer = found or ("", "", "")
    limiter, lock = _shared(app)
    signer = None

    def current():
        fresh = _identity(app)
        if fresh != found:
            _forget(app, signer)
        return fresh and fresh[:2]

    reading = machine_reading if machine_reading is not None else machine_identity()
    store = UserKey.Store(state_dir=app.state_dir, owner=app.owner, subject=sub, device_uid=uid,
                          identity=reading, current=current)
    if issuer:
        try:
            _apply_cached_revocations(store, issuer)
        except UserKey.Error:
            _forget(app, getattr(app, "_user_key_signer", None))
            raise
    signer = Signer(store, limiter=limiter, lock=lock)
    if found:
        with _GUARD:
            if (getattr(app, "_user_key_epoch", 0) == epoch
                    and getattr(app, "_user_key_signer", None) in (None, replacing)):
                app._user_key_signer = signer
    return signer


def signer_for(app) -> Signer:
    signer = getattr(app, "_user_key_signer", None)
    current = machine_identity()
    if signer is None:
        return compose(app, machine_reading=current)
    store = getattr(signer, "store", None)
    if store is not None and current.status != "unreadable" and current.fingerprint != store.fingerprint:
        return compose(app, machine_reading=current, replacing=signer)
    return signer


def preauthorize(method, app, params, *, trusted_message_origin=None):
    """Refuse a relayed origin before schema validation; JSON cannot set origin."""
    if trusted_message_origin in (None, "ipc", "daemon"):
        return
    peer_pid = getattr(getattr(app, "_ipc_peer", None), "pid", None)
    caller = Caller("worker" if trusted_message_origin == "worker" else "session", "unverified", frozenset(), pid=peer_pid)
    try:
        signer = signer_for(app)
    except UserKey.Error:
        raise UserKey.Error(ipc_errors.LOCAL_OPERATOR_REQUIRED) from None
    signer.refuse(method, caller, ipc_errors.LOCAL_OPERATOR_REQUIRED)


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
