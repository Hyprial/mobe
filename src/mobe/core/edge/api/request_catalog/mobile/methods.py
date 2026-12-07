'''Internal daemon request management methods for mobile pairing and revocation.'''

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import DaemonRequestError, MethodError, MethodSpec, ipc_errors as E

from .codec import (
    DEFAULT_MOBILE_PORT, NODEKEY_RE, TAILCAT_ADDRESS_RE,
    derive_target_host, encode_intro_code, encode_pairing_code,
)
from .state import MobileAccessStore

FORWARDING_UNAVAILABLE = 'FORWARDING_UNAVAILABLE'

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
        retry='never' if mutates else 'safe', audience=('internal',),
        http_exposed=False, http_binding=None, confirmation='none',
    )


_PENDING_SCHEMA = _obj(
    {'status': {'enum': ['PENDING_CONFIRM', 'CONFIRMED']}, 'targetHost': _TARGET_HOST, 'expiresAtMs': _UINT, 'clientPublic': _null(_NODEKEY), 'installationName': _null(_NAME)},
    ('status', 'targetHost', 'expiresAtMs', 'clientPublic', 'installationName'),
)
_BINDING_SCHEMA = _obj(
    {'bindingId': _NONEMPTY, 'clientPublic': _NODEKEY, 'installationName': _NAME, 'status': {'enum': ['ACTIVE', 'REVOKED']}, 'createdAtMs': _UINT, 'revokedAtMs': _null(_UINT)},
    ('bindingId', 'clientPublic', 'installationName', 'status', 'createdAtMs', 'revokedAtMs'),
)

MOBILE_PAIR_CREATE_SPEC = _spec(
    'mobile.pair.create',
    _obj({'port': {'type': 'integer', 'minimum': 1024, 'maximum': 65535}}),
    _obj(
        {'targetHost': _TARGET_HOST, 'expiresAtMs': _UINT, 'generation': _UINT, 'pairingCode': _NONEMPTY, 'shortCode': {'type': 'string', 'pattern': r'^[1-9][0-9]{7}$'}, 'introCode': _NONEMPTY},
        ('targetHost', 'expiresAtMs', 'generation', 'pairingCode', 'shortCode', 'introCode'),
    ),
    (MethodError(FORWARDING_UNAVAILABLE),),
)
MOBILE_PAIR_STATUS_SPEC = _spec(
    'mobile.pair.status',
    _obj({}),
    _obj({'targetHost': _null(_TARGET_HOST), 'generation': _UINT, 'pending': _null(_PENDING_SCHEMA), 'bindings': {'type': 'array', 'items': _BINDING_SCHEMA}}, ('targetHost', 'generation', 'pending', 'bindings')),
    mutates=False,
)
MOBILE_PAIR_CONFIRM_SPEC = _spec(
    'mobile.pair.confirm',
    _obj({'clientPublic': _NODEKEY}, ('clientPublic',)),
    _obj({'status': {'const': 'confirmed'}, 'targetHost': _TARGET_HOST, 'clientPublic': _NODEKEY, 'installationName': _NAME, 'expiresAtMs': _UINT, 'generation': _UINT}, ('status', 'targetHost', 'clientPublic', 'installationName', 'expiresAtMs', 'generation')),
    (MethodError(E.PREVIEW_EXPIRED, _REASON), MethodError(E.TARGET_NOT_FOUND, _REASON)),
)
MOBILE_PAIR_REVOKE_SPEC = _spec(
    'mobile.pair.revoke',
    _obj({'bindingId': _NONEMPTY, 'clientPublic': _NODEKEY}),
    _obj({'revoked': {'const': True}, 'bindingId': _NONEMPTY, 'clientPublic': _NODEKEY, 'generation': _UINT}, ('revoked', 'bindingId', 'clientPublic', 'generation')),
    (MethodError(E.TARGET_NOT_FOUND, _REASON),),
)


def require_serving_owner_uid(app: Any) -> str:
    '''Return the serving daemon's trusted owner UID or raise a wire error.'''
    is_ready = getattr(app, 'is_restore_complete', None)
    if callable(is_ready) and not is_ready():
        raise E.DaemonRestoringError('daemon restore is in progress')
    fn = getattr(app, 'trusted_owner_uid', None)
    uid = fn() if callable(fn) else None
    if not isinstance(uid, str) or not uid.strip():
        raise DaemonRequestError(E.TARGET_UNRESOLVED, 'serving daemon has no trusted owner uid binding')
    return uid.strip()


def _store(app: Any) -> MobileAccessStore:
    fn = getattr(app, 'mobile_access_store', None)
    s = fn() if callable(fn) else None
    if isinstance(s, MobileAccessStore):
        return s
    raise DaemonRequestError(E.DAEMON_ERROR, 'mobile access store is not configured')


def _live_server_public(app: Any) -> str | None:
    fn = getattr(app, 'mobile_forwarding_server_public', None)
    pub = fn() if callable(fn) else None
    return pub if isinstance(pub, str) and NODEKEY_RE.fullmatch(pub) else None


def _read_forwarding_intro(app: Any) -> tuple[str, str]:
    fn = getattr(app, 'mobile_forwarding_intro', None)
    intro = fn() if callable(fn) else None
    if not isinstance(intro, tuple) or len(intro) != 2:
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'forwarding sidecar is not ready')
    addr, pub = intro
    if not isinstance(addr, str) or not TAILCAT_ADDRESS_RE.fullmatch(addr) or not isinstance(pub, str) or not NODEKEY_RE.fullmatch(pub):
        raise DaemonRequestError(FORWARDING_UNAVAILABLE, 'forwarding intro metadata is invalid')
    return addr, pub


def mobile_pair_create_handler(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    addr, pub = _read_forwarding_intro(app)
    c = _store(app).create(owner_uid=uid, target_host=derive_target_host(uid, pub))
    return {
        'targetHost': c.target_host, 'expiresAtMs': c.expires_at_ms, 'generation': c.generation,
        'pairingCode': encode_pairing_code(target_host=c.target_host, secret=c.secret, expires_at_ms=c.expires_at_ms),
        'shortCode': c.short_code,
        'introCode': encode_intro_code(target_host=c.target_host, address=addr, server_public=pub, port=params.get('port', DEFAULT_MOBILE_PORT)),
    }


def mobile_pair_status_handler(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    pub = _live_server_public(app)
    snap = _store(app).status_snapshot(owner_uid=uid)
    p = snap.pending
    return {
        'targetHost': None if pub is None else derive_target_host(uid, pub),
        'generation': snap.generation,
        'pending': None if p is None else {'status': p.status, 'targetHost': p.target_host, 'expiresAtMs': p.expires_at_ms, 'clientPublic': p.client_public, 'installationName': p.installation_name},
        'bindings': [{'bindingId': b.binding_id, 'clientPublic': b.client_public, 'installationName': b.installation_name, 'status': b.status, 'createdAtMs': b.created_at_ms, 'revokedAtMs': b.revoked_at_ms} for b in snap.bindings],
    }


def mobile_pair_confirm_handler(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    c = _store(app).confirm(owner_uid=uid, client_public=params['clientPublic'])
    return {'status': 'confirmed', 'targetHost': c.target_host, 'clientPublic': c.client_public, 'installationName': c.installation_name, 'expiresAtMs': c.expires_at_ms, 'generation': c.generation}


def mobile_pair_revoke_handler(app: Any, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> dict[str, Any]:
    uid = require_serving_owner_uid(app)
    r = _store(app).revoke(owner_uid=uid, binding_id=params.get('bindingId'), client_public=params.get('clientPublic'))
    return {'revoked': True, 'bindingId': r.binding_id, 'clientPublic': r.client_public, 'generation': r.generation}


MOBILE_BINDINGS = (
    (MOBILE_PAIR_CREATE_SPEC, mobile_pair_create_handler),
    (MOBILE_PAIR_STATUS_SPEC, mobile_pair_status_handler),
    (MOBILE_PAIR_CONFIRM_SPEC, mobile_pair_confirm_handler),
    (MOBILE_PAIR_REVOKE_SPEC, mobile_pair_revoke_handler),
)
