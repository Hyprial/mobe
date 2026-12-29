'''Local owner daemon request methods for mobile pairing and revocation.

The ``mobile.pair.*`` methods serve the local owner through the GUI. The CLI also exposes
create, status, confirm and revoke. Unpaired phones can only submit pair and pair-status frames.
``mobile.pair.create`` also returns ``pairingLink``, the pairing QR payload built by
``codec.encode_pairing_link``, so the CLI and GUI render the same bytes.
'''

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from mobe.kernel import DaemonRequestError, HttpBinding, IdentityBinding, MethodError, MethodSpec, ipc_errors as E

from ...ports import MobilePort
from .codec import (
    DEFAULT_MOBILE_PORT, NODEKEY_RE, TAILCAT_ADDRESS_RE,
    derive_target_host, encode_intro_code, encode_pairing_code, encode_pairing_link, pairing_request_id,
)
from .state import MobileAccessStore

FORWARDING_UNAVAILABLE = 'FORWARDING_UNAVAILABLE'
SIDECAR_EXPOSE_UNSUPPORTED = 'SIDECAR_EXPOSE_UNSUPPORTED'
_MOBILE_LOCAL_TARGET_RE = re.compile(r'local:[0-9a-f]{32}')

_TARGET_HOST = {'type': 'string', 'pattern': r'^h\.[a-z2-7]{26}$'}
_NODEKEY = {'type': 'string', 'pattern': r'^nodekey:[0-9a-f]{64}$'}
_NONEMPTY = {'type': 'string', 'minLength': 1}
_NAME = {'type': 'string', 'minLength': 1, 'maxLength': 64}
_UINT = {'type': 'integer', 'minimum': 0}
_REASON = {'type': 'object', 'properties': {'reason': _NONEMPTY}, 'required': ['reason'], 'additionalProperties': False}
_BASE_ERRORS = (MethodError(E.INVALID_ARGUMENT), MethodError(E.TARGET_UNRESOLVED), MethodError(E.DAEMON_RESTORING), MethodError(E.DAEMON_ERROR))


def _null(schema: dict[str, Any]) -> dict[str, Any]:
    return {'anyOf': [schema, {'type': 'null'}]}


def _obj(props: dict[str, Any], req: tuple[str, ...] = ()) -> dict[str, Any]:
    s: dict[str, Any] = {'type': 'object', 'properties': props, 'additionalProperties': False}
    if req:
        s['required'] = list(req)
    return s


def _spec(name: str, params: dict[str, Any], result: dict[str, Any], extra: tuple[MethodError, ...] = (), *, mutates: bool = True) -> MethodSpec:
    return MethodSpec(
        name=name, owner='daemon.mobile', params_schema=params, result_schema=result,
        errors=_BASE_ERRORS + extra, mode='unary', mutates=mutates,
        retry='never' if mutates else 'safe', audience=('local-operator', 'internal'),
        http_exposed=True, http_binding=HttpBinding(IdentityBinding('none')), confirmation='none',
    )


_REQUEST_ID = {'type': 'string', 'pattern': r'^[0-9a-f]{8}$'}
_PAIRING_ID = {'type': 'string', 'pattern': r'^[0-9a-f]{32}$'}
_PENDING_SCHEMA = _obj(
    {'status': {'enum': ['PENDING_CONFIRM', 'CONFIRMED']}, 'targetHost': _TARGET_HOST, 'expiresAtMs': _UINT, 'clientPublic': _null(_NODEKEY), 'installationName': _null(_NAME), 'requestId': _null(_REQUEST_ID), 'pairingId': _PAIRING_ID},
    ('status', 'targetHost', 'expiresAtMs', 'clientPublic', 'installationName', 'requestId'),
)
_BINDING_SCHEMA = _obj(
    {'bindingId': _NONEMPTY, 'clientPublic': _NODEKEY, 'installationName': _NAME, 'status': {'enum': ['ACTIVE', 'REVOKED']}, 'createdAtMs': _UINT, 'revokedAtMs': _null(_UINT)},
    ('bindingId', 'clientPublic', 'installationName', 'status', 'createdAtMs', 'revokedAtMs'),
)

MOBILE_PAIR_CREATE_SPEC = _spec(
    'mobile.pair.create',
    _obj({'port': {'type': 'integer', 'minimum': 1024, 'maximum': 65535}}),
    _obj(
        {'targetHost': _TARGET_HOST, 'expiresAtMs': _UINT, 'generation': _UINT, 'pairingId': _PAIRING_ID, 'pairingCode': _NONEMPTY, 'shortCode': {'type': 'string', 'pattern': r'^[1-9][0-9]{7}$'}, 'introCode': _NONEMPTY, 'pairingLink': {'type': 'string', 'pattern': r'^mobe://pair\?v=1&'}},
        ('targetHost', 'expiresAtMs', 'generation', 'pairingCode', 'shortCode', 'introCode', 'pairingLink'),
    ),
    (MethodError(FORWARDING_UNAVAILABLE), MethodError(SIDECAR_EXPOSE_UNSUPPORTED)),
)
MOBILE_PAIR_STATUS_SPEC = _spec(
    'mobile.pair.status',
    _obj({}),
    _obj({'targetHost': _null(_TARGET_HOST), 'generation': _UINT, 'pending': _null(_PENDING_SCHEMA), 'bindings': {'type': 'array', 'items': _BINDING_SCHEMA}}, ('targetHost', 'generation', 'pending', 'bindings')),
    mutates=False,
)
MOBILE_PAIR_CONFIRM_SPEC = _spec(
    'mobile.pair.confirm',
    _obj({'clientPublic': _NODEKEY, 'requestId': _REQUEST_ID, 'pairingId': _PAIRING_ID}),
    _obj({'status': {'const': 'confirmed'}, 'targetHost': _TARGET_HOST, 'clientPublic': _NODEKEY, 'installationName': _NAME, 'expiresAtMs': _UINT, 'generation': _UINT}, ('status', 'targetHost', 'clientPublic', 'installationName', 'expiresAtMs', 'generation')),
    (MethodError(E.PREVIEW_EXPIRED, _REASON), MethodError(E.TARGET_NOT_FOUND, _REASON), MethodError(E.AMBIGUOUS_TARGET, _REASON)),
)
MOBILE_PAIR_REJECT_SPEC = _spec(
    'mobile.pair.reject',
    _obj({'clientPublic': _NODEKEY, 'pairingId': _PAIRING_ID}, ('clientPublic', 'pairingId')),
    _obj({'rejected': {'const': True}, 'pairingId': _PAIRING_ID}, ('rejected', 'pairingId')),
    (MethodError(E.PREVIEW_EXPIRED, _REASON), MethodError(E.TARGET_NOT_FOUND, _REASON)),
)
MOBILE_PAIR_REVOKE_SPEC = _spec(
    'mobile.pair.revoke',
    _obj({'bindingId': _NONEMPTY, 'clientPublic': _NODEKEY}),
    _obj({'revoked': {'const': True}, 'bindingId': _NONEMPTY, 'clientPublic': _NODEKEY, 'generation': _UINT}, ('revoked', 'bindingId', 'clientPublic', 'generation')),
    (MethodError(E.TARGET_NOT_FOUND, _REASON),),
)


def require_serving_owner_uid(app: MobilePort) -> str:
    '''Return the serving daemon's trusted owner UID or raise a wire error.'''
    is_ready = app.is_restore_complete
    if is_ready is not None and not is_ready():
        raise E.DaemonRestoringError('daemon restore is in progress')
    fn = app.trusted_owner_uid
    uid = fn() if fn is not None else None
    if not isinstance(uid, str) or not uid.strip():
        raise DaemonRequestError(E.TARGET_UNRESOLVED, 'serving daemon has no trusted owner uid binding')
    return uid.strip()


def _store(app: MobilePort) -> MobileAccessStore:
    fn = app.mobile_access_store
    s = fn() if fn is not None else None
    if isinstance(s, MobileAccessStore):
        return s
    raise DaemonRequestError(E.DAEMON_ERROR, 'mobile access store is not configured')


def _live_server_public(app: MobilePort) -> str | None:
    fn = app.mobile_forwarding_server_public
    pub = fn() if fn is not None else None
    return pub if isinstance(pub, str) and NODEKEY_RE.fullmatch(pub) else None


def _read_forwarding_intro(app: MobilePort) -> tuple[str, str]:
    fn = app.mobile_forwarding_intro
    intro = fn() if fn is not None else None
    if not isinstance(intro, tuple) or len(intro) != 2:
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'forwarding sidecar is not ready')
    addr, pub = intro
    if not isinstance(addr, str) or not TAILCAT_ADDRESS_RE.fullmatch(addr) or not isinstance(pub, str) or not NODEKEY_RE.fullmatch(pub):
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'forwarding intro metadata is invalid')
    return addr, pub


def _mobile_ingress_target(app: MobilePort) -> str:
    fn = app.mobile_ingress_target
    if fn is not None:
        target = fn()
        if isinstance(target, str) and _MOBILE_LOCAL_TARGET_RE.fullmatch(target) is not None:
            return target
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'mobile admission listener is not running')
    raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'mobile admission listener is not configured')


def _active_mobile_port(store: MobileAccessStore, owner_uid: str) -> int | None:
    if not store.needs_exposure(owner_uid):
        return None
    persisted = store.exposed_port()
    return persisted if type(persisted) is int else DEFAULT_MOBILE_PORT


def _ensure_mobile_exposure(app: MobilePort, owner_uid: str, store: MobileAccessStore, requested_port: int | None) -> int:
    active_port = _active_mobile_port(store, owner_uid)
    if active_port is not None:
        if requested_port is not None and requested_port != active_port:
            raise DaemonRequestError(E.INVALID_ARGUMENT, f'mobile ingress port is already active on {active_port}')
        port = active_port
    else:
        port = requested_port if requested_port is not None else DEFAULT_MOBILE_PORT
    expose = app.mobile_expose
    if expose is None:
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'forwarding sidecar is not ready')
    target = _mobile_ingress_target(app)
    try:
        expose(port, target, unexpose_previous=(active_port is None))
    except RuntimeError as error:
        if getattr(error, 'code', None) == SIDECAR_EXPOSE_UNSUPPORTED:
            raise DaemonRequestError(SIDECAR_EXPOSE_UNSUPPORTED, str(error)) from error
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, str(error)) from error
    store.exposure_open = True
    return port


def retire_unused_exposure(app: MobilePort, store: MobileAccessStore, owner_uid: str) -> None:
    if store.needs_exposure(owner_uid):
        return
    unexpose = app.mobile_unexpose
    if unexpose is not None and unexpose():
        store.set_exposed_port(None)
        store.exposure_open = False


def desired_mobile_exposure_for_app(app: MobilePort) -> tuple[int, str] | None:
    '''Return (port, local_target) when mobile access should stay exposed.'''
    target_fn = app.mobile_ingress_target
    target = target_fn() if target_fn is not None else None
    if not isinstance(target, str) or _MOBILE_LOCAL_TARGET_RE.fullmatch(target) is None:
        return None
    uid_fn = app.trusted_owner_uid
    uid = uid_fn() if uid_fn is not None else None
    store_fn = app.mobile_access_store
    store = store_fn() if store_fn is not None else None
    if not isinstance(uid, str) or not uid.strip() or not isinstance(store, MobileAccessStore):
        return None
    active_port = _active_mobile_port(store, uid.strip())
    return None if active_port is None else (active_port, target)


def mobile_pair_create_handler(app: MobilePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    store = _store(app)
    with store.exposure_lock:
        uid = require_serving_owner_uid(app)
        addr, pub = _read_forwarding_intro(app)
        active_port = _ensure_mobile_exposure(app, uid, store, params.get('port'))
        try:
            c = store.create(owner_uid=uid, target_host=derive_target_host(uid, pub), exposed_port=active_port)
        except Exception:
            retire_unused_exposure(app, store, uid)
            raise
    return {
        'targetHost': c.target_host, 'expiresAtMs': c.expires_at_ms, 'generation': c.generation,
        'pairingId': c.pairing_id,
        'pairingCode': encode_pairing_code(target_host=c.target_host, secret=c.secret, expires_at_ms=c.expires_at_ms),
        'shortCode': c.short_code,
        'introCode': encode_intro_code(target_host=c.target_host, address=addr, server_public=pub, port=active_port),
        'pairingLink': encode_pairing_link(
            target_host=c.target_host, address=addr, server_public=pub, port=active_port,
            secret=c.secret, expires_at_ms=c.expires_at_ms,
        ),
    }


def mobile_pair_status_handler(app: MobilePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    pub = _live_server_public(app)
    snap = _store(app).status_snapshot(owner_uid=uid)
    p = snap.pending
    return {
        'targetHost': None if pub is None else derive_target_host(uid, pub),
        'generation': snap.generation,
        'pending': None if p is None else {'status': p.status, 'targetHost': p.target_host, 'expiresAtMs': p.expires_at_ms, 'clientPublic': p.client_public, 'installationName': p.installation_name, 'requestId': None if p.client_public is None else pairing_request_id(p.client_public), 'pairingId': p.pairing_id},
        'bindings': [{'bindingId': b.binding_id, 'clientPublic': b.client_public, 'installationName': b.installation_name, 'status': b.status, 'createdAtMs': b.created_at_ms, 'revokedAtMs': b.revoked_at_ms} for b in snap.bindings],
    }


def mobile_pair_confirm_handler(app: MobilePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    c = _store(app).confirm(owner_uid=uid, client_public=params.get('clientPublic'), request_id=params.get('requestId'), pairing_id=params.get('pairingId'))
    return {'status': 'confirmed', 'targetHost': c.target_host, 'clientPublic': c.client_public, 'installationName': c.installation_name, 'expiresAtMs': c.expires_at_ms, 'generation': c.generation}


def mobile_pair_reject_handler(app: MobilePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    _store(app).reject(owner_uid=uid, client_public=params.get('clientPublic'), pairing_id=params.get('pairingId'))
    return {'rejected': True, 'pairingId': params['pairingId']}


def mobile_pair_revoke_handler(app: MobilePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    store = _store(app)
    with store.exposure_lock:
        uid = require_serving_owner_uid(app)
        r = store.revoke(owner_uid=uid, binding_id=params.get('bindingId'), client_public=params.get('clientPublic'))
        retire_unused_exposure(app, store, uid)
    return {'revoked': True, 'bindingId': r.binding_id, 'clientPublic': r.client_public, 'generation': r.generation}


MOBILE_BINDINGS = (
    (MOBILE_PAIR_CREATE_SPEC, mobile_pair_create_handler),
    (MOBILE_PAIR_STATUS_SPEC, mobile_pair_status_handler),
    (MOBILE_PAIR_CONFIRM_SPEC, mobile_pair_confirm_handler),
    (MOBILE_PAIR_REJECT_SPEC, mobile_pair_reject_handler),
    (MOBILE_PAIR_REVOKE_SPEC, mobile_pair_revoke_handler),
)
