'''Persistent mobile pairing state machine and bearer authorization store.'''

from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from mobe.kernel import DaemonRequestError, atomic_json_write, fsync_directory, ipc_errors as E

from .codec import (
    BEARER_RE, MAX_PAIR_ATTEMPTS, MAX_PAIR_STATUS_POLLS, NODEKEY_RE, PAIRING_TTL_MS, REQUEST_ID_RE, pairing_request_id,
    SHA256_HEX_RE, TARGET_HOST_RE, generate_bearer, generate_pairing_secret, generate_short_code,
    is_valid_pairing_secret, sha256_hex, short_code_to_secret, validate_installation_name,
)

STATE_SCHEMA_VERSION = 1
STATE_RELPATH = Path('state') / 'mobile-access.json'

_LOGGER = logging.getLogger(__name__)
_PAIRING_ID_RE = re.compile(r'[0-9a-f]{32}')
_PENDING_STATUSES = frozenset({'PENDING_CONFIRM', 'CONFIRMED'})
_BINDING_STATUSES = frozenset({'ACTIVE', 'REVOKED'})
_INV, _AUTH, _NF, _EXP, _RL = E.INVALID_ARGUMENT, E.CALLER_NOT_AUTHORIZED, E.TARGET_NOT_FOUND, E.PREVIEW_EXPIRED, E.RATE_LIMITED

ClockMs = Callable[[], int]
LogCallback = Callable[..., Any]


class MobileAccessError(DaemonRequestError):
    '''Typed error raised by MobileAccessStore using frozen wire codes.'''


def _err(code: str, msg: str, reason: str | None = None) -> MobileAccessError:
    return MobileAccessError(code, msg, data=None if reason is None else {'reason': reason})


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode('utf-8'), b.encode('utf-8'))


def match_request_id(waiting: list[str], request_id: str) -> str:
    '''Return the one waiting client key whose short id is ``request_id``; refuse a miss or an ambiguous id.'''
    matches = [cp for cp in waiting if _eq(pairing_request_id(cp), request_id)]
    if len(matches) > 1:
        raise _err(E.AMBIGUOUS_TARGET, 'requestId matches more than one waiting phone; allow it by its full clientPublic', 'request-id-ambiguous')
    if not matches:
        raise _err(_NF, 'requestId does not match a waiting phone')
    return matches[0]


def _req_owner(v: object, label: str = 'ownerUid') -> str:
    if not isinstance(v, str) or not v:
        raise _err(_INV, f'{label} is required')
    return v


def _req_pat(v: object, pat: re.Pattern[str], label: str) -> str:
    if not isinstance(v, str) or not pat.fullmatch(v):
        raise _err(_INV, f'invalid {label}')
    return v


def _rs(d: dict[str, Any], k: str, pat: re.Pattern[str] | None = None) -> str:
    v = d.get(k)
    if not isinstance(v, str) or not v or (pat is not None and not pat.fullmatch(v)):
        raise ValueError(f'invalid {k}')
    return v


def _ru(d: dict[str, Any], k: str, default: int | None = None) -> int:
    v = d.get(k, default)
    if type(v) is not int or v < 0:
        raise ValueError(f'invalid {k}')
    return v


def _ou(d: dict[str, Any], k: str) -> int | None:
    v = d.get(k)
    if v is not None and (type(v) is not int or v < 0):
        raise ValueError(f'invalid {k}')
    return v


def _opt_port(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if value is not None and (type(value) is not int or value < 1024 or value > 65535):
        raise ValueError(f"invalid {key}")
    return value


@dataclass(slots=True)
class PendingPairing:
    status: str
    target_host: str
    owner_uid: str
    secret_hash: str
    code_secret_hash: str
    created_at_ms: int
    expires_at_ms: int
    generation: int
    attempts: int = 0
    status_polls: int = 0
    client_public: str | None = None
    installation_name: str | None = None
    requested_at_ms: int | None = None
    confirmed_at_ms: int | None = None
    pairing_id: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            'status': self.status, 'targetHost': self.target_host, 'ownerUid': self.owner_uid,
            'secretHash': self.secret_hash, 'codeSecretHash': self.code_secret_hash,
            'createdAtMs': self.created_at_ms, 'expiresAtMs': self.expires_at_ms,
            'generation': self.generation, 'attempts': self.attempts, 'statusPolls': self.status_polls,
            'clientPublic': self.client_public, 'installationName': self.installation_name,
            'requestedAtMs': self.requested_at_ms, 'confirmedAtMs': self.confirmed_at_ms,
            'pairingId': self.pairing_id,
        }

    @classmethod
    def from_json(cls, d: object) -> PendingPairing:
        if not isinstance(d, dict) or d.get('status') not in _PENDING_STATUSES:
            raise ValueError('invalid pendingPairing')
        cp = d.get('clientPublic')
        if cp is not None and (not isinstance(cp, str) or not NODEKEY_RE.fullmatch(cp)):
            raise ValueError('invalid clientPublic')
        rn = d.get('installationName')
        return cls(
            d['status'], _rs(d, 'targetHost', TARGET_HOST_RE), _rs(d, 'ownerUid'),
            _rs(d, 'secretHash', SHA256_HEX_RE), _rs(d, 'codeSecretHash', SHA256_HEX_RE),
            _ru(d, 'createdAtMs'), _ru(d, 'expiresAtMs'), _ru(d, 'generation'),
            _ru(d, 'attempts', 0), _ru(d, 'statusPolls', 0), cp,
            None if rn is None else validate_installation_name(rn),
            _ou(d, 'requestedAtMs'), _ou(d, 'confirmedAtMs'),
            None if d.get('pairingId') is None else _rs(d, 'pairingId', _PAIRING_ID_RE),
        )


@dataclass(frozen=True, slots=True)
class PairingTombstone:
    secret_hash: str
    code_secret_hash: str
    expires_at_ms: int
    rejected_client: str | None = None
    rejected_host: str | None = None
    rejected_owner: str | None = None

    def to_json(self) -> dict[str, Any]:
        data = {'secretHash': self.secret_hash, 'codeSecretHash': self.code_secret_hash, 'expiresAtMs': self.expires_at_ms}
        if self.rejected_client is not None:
            data.update(rejectedClient=self.rejected_client, rejectedHost=self.rejected_host, rejectedOwner=self.rejected_owner)
        return data

    @classmethod
    def from_json(cls, d: object) -> PairingTombstone:
        if not isinstance(d, dict):
            raise ValueError('tombstone must be an object')
        denied = 'rejectedClient' in d
        return cls(
            _rs(d, 'secretHash', SHA256_HEX_RE), _rs(d, 'codeSecretHash', SHA256_HEX_RE), _ru(d, 'expiresAtMs'),
            _rs(d, 'rejectedClient', NODEKEY_RE) if denied else None,
            _rs(d, 'rejectedHost', TARGET_HOST_RE) if denied else None,
            _rs(d, 'rejectedOwner') if denied else None,
        )


@dataclass(slots=True)
class MobileBinding:
    binding_id: str
    status: str
    target_host: str
    owner_uid: str
    client_public: str
    installation_name: str
    bearer_hash: str
    generation: int
    created_at_ms: int
    revoked_at_ms: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            'bindingId': self.binding_id, 'status': self.status, 'targetHost': self.target_host,
            'ownerUid': self.owner_uid, 'clientPublic': self.client_public,
            'installationName': self.installation_name, 'bearerHash': self.bearer_hash,
            'generation': self.generation, 'createdAtMs': self.created_at_ms, 'revokedAtMs': self.revoked_at_ms,
        }

    @classmethod
    def from_json(cls, d: object) -> MobileBinding:
        if not isinstance(d, dict) or d.get('status') not in _BINDING_STATUSES:
            raise ValueError('invalid binding')
        return cls(
            _rs(d, 'bindingId'), d['status'], _rs(d, 'targetHost', TARGET_HOST_RE), _rs(d, 'ownerUid'),
            _rs(d, 'clientPublic', NODEKEY_RE), validate_installation_name(d.get('installationName')),
            _rs(d, 'bearerHash', SHA256_HEX_RE), _ru(d, 'generation'), _ru(d, 'createdAtMs'), _ou(d, 'revokedAtMs'),
        )


@dataclass(frozen=True, slots=True)
class CreatedPairing:
    target_host: str
    expires_at_ms: int
    generation: int
    secret: str
    short_code: str
    pairing_id: str


@dataclass(frozen=True, slots=True)
class ConfirmedPairing:
    target_host: str
    client_public: str
    installation_name: str
    expires_at_ms: int
    generation: int


@dataclass(frozen=True, slots=True)
class RevokedBinding:
    binding_id: str
    client_public: str
    generation: int


@dataclass(frozen=True, slots=True)
class PendingSummary:
    status: str
    target_host: str
    expires_at_ms: int
    client_public: str | None
    installation_name: str | None
    pairing_id: str


@dataclass(frozen=True, slots=True)
class BindingSummary:
    binding_id: str
    client_public: str
    installation_name: str
    status: str
    created_at_ms: int
    revoked_at_ms: int | None


@dataclass(frozen=True, slots=True)
class MobileStatusSnapshot:
    generation: int
    pending: PendingSummary | None
    bindings: tuple[BindingSummary, ...]


@dataclass(frozen=True, slots=True)
class PairRequestResult:
    status: str
    expires_at_ms: int
    generation: int


@dataclass(frozen=True, slots=True)
class PairStatusResult:
    status: str
    generation: int
    expires_at_ms: int
    bearer: str | None = None
    binding_id: str | None = None


_StateSnapshot = tuple[int, PendingPairing | None, list[MobileBinding], list[PairingTombstone], int | None]


def mobile_access_store_path(mobe_home: Path) -> Path:
    return Path(mobe_home) / STATE_RELPATH


def _default_clock_ms() -> int:
    return int(time.time() * 1000)


class MobileAccessStore:
    '''Locked in-memory and atomic on-disk store for mobile pairings and bindings.'''

    def __init__(self, path: Path, *, clock_ms: ClockMs | None = None, log: LogCallback | None = None) -> None:
        self._path, self._clock_ms, self._log = Path(path), clock_ms or _default_clock_ms, log
        self._lock = threading.Lock()
        self.exposure_lock = threading.Lock()
        self._gen = 0
        self._pending: PendingPairing | None = None
        self._bindings: list[MobileBinding] = []
        self._tombstones: list[PairingTombstone] = []
        self._exposed_port: int | None = None
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def generation(self) -> int:
        with self._lock:
            return self._gen

    def _warn(self, event: str, **fields: Any) -> None:
        if self._log is not None:
            try:
                self._log('warn', 'mobile', event, **fields)
                return
            except Exception:
                pass
        _LOGGER.warning('%s %s', event, fields)

    def _load(self) -> None:
        try:
            raw = self._path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as err:
            self._warn('mobile.access_store.read_failed', reason=type(err).__name__)
            return
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or parsed.get('schemaVersion') != STATE_SCHEMA_VERSION:
                raise ValueError('invalid schemaVersion')
            gen, rp = _ru(parsed, 'generation'), parsed.get('pendingPairing')
            pending = None if rp is None else PendingPairing.from_json(rp)
            rb, rt = parsed.get('bindings', []), parsed.get('tombstones', [])
            if not isinstance(rb, list) or not isinstance(rt, list):
                raise ValueError('bindings and tombstones must be lists')
            bindings = [MobileBinding.from_json(x) for x in rb]
            tombstones = [PairingTombstone.from_json(x) for x in rt]
            exposed_port = _opt_port(parsed, 'exposedPort')
        except (ValueError, TypeError, RecursionError) as err:
            self._warn('mobile.access_store.corrupt', reason=type(err).__name__)
            return
        self._gen, self._pending, self._bindings, self._tombstones, self._exposed_port = gen, pending, bindings, tombstones, exposed_port

    def _snap(self) -> _StateSnapshot:
        return (self._gen, None if self._pending is None else replace(self._pending), [replace(x) for x in self._bindings], list(self._tombstones), self._exposed_port)

    def _persist(self, snap: _StateSnapshot) -> None:
        try:
            atomic_json_write(self._path, {
                'schemaVersion': STATE_SCHEMA_VERSION, 'generation': self._gen,
                'exposedPort': self._exposed_port,
                'pendingPairing': None if self._pending is None else self._pending.to_json(),
                'bindings': [x.to_json() for x in self._bindings], 'tombstones': [x.to_json() for x in self._tombstones],
            })
            try:
                fsync_directory(self._path.parent)
            except OSError:
                pass
        except BaseException:
            self._gen, self._pending, self._bindings, self._tombstones, self._exposed_port = snap
            raise

    def _has_live_access(self, now: int, owner_uid: str | None = None) -> bool:
        p = self._pending
        return (
            (p is not None and now < p.expires_at_ms and (owner_uid is None or owner_uid == p.owner_uid))
            or any(x.status == 'ACTIVE' and (owner_uid is None or owner_uid == x.owner_uid) for x in self._bindings)
            or any(x.rejected_client is not None and now < x.expires_at_ms and
                   (owner_uid is None or owner_uid == x.rejected_owner) for x in self._tombstones)
        )

    def needs_exposure(self, owner_uid: str) -> bool:
        with self._lock:
            return self._has_live_access(self._clock_ms(), owner_uid)

    def retire_expired_exposure(self) -> bool:
        with self._lock:
            now = self._clock_ms()
            retire = self._exposed_port is not None and not self._has_live_access(now)
            if not retire and not any(t.rejected_client is not None and t.expires_at_ms <= now for t in self._tombstones):
                return False
            snap = self._snap()
            self._prune(now)
            self._sync_exposed_port(now)
            self._persist(snap)
            return retire

    def _sync_exposed_port(self, now: int) -> None:
        if not self._has_live_access(now):
            self._exposed_port = None

    def exposed_port(self) -> int | None:
        with self._lock:
            return self._exposed_port if self._has_live_access(self._clock_ms()) else None

    def set_exposed_port(self, port: int | None) -> None:
        if port is not None and (type(port) is not int or port < 1024 or port > 65535):
            raise _err(_INV, 'invalid exposedPort')
        with self._lock:
            effective = port if port is not None and self._has_live_access(self._clock_ms()) else None
            if self._exposed_port == effective:
                return
            if effective is None and not self._path.exists():
                self._exposed_port = None
                return
            snap = self._snap()
            self._exposed_port = effective
            self._persist(snap)

    def _prune(self, now: int) -> None:
        self._tombstones = [x for x in self._tombstones if x.expires_at_ms > now]

    def _tombstone(self, p: PendingPairing | None, now: int) -> None:
        self._prune(now)
        if p is not None and p.expires_at_ms > now:
            self._tombstones.append(PairingTombstone(p.secret_hash, p.code_secret_hash, p.expires_at_ms))

    def _expire(self, now: int, snap: _StateSnapshot) -> None:
        self._prune(now)
        self._pending = None
        self._sync_exposed_port(now)
        self._persist(snap)
        raise _err(_EXP, 'pairing expired', 'pairing-expired')

    def bump_generation(self) -> int:
        with self._lock:
            try:
                exists = self._path.exists()
            except OSError as err:
                self._gen = max(self._gen, 1)
                self._warn('mobile.access_store.bump_failed', reason=type(err).__name__)
                return self._gen
            if not exists:
                self._gen = max(self._gen, 1)
                return self._gen
            snap = self._snap()
            self._gen += 1
            try:
                self._persist(snap)
            except OSError as err:
                self._warn('mobile.access_store.bump_failed', reason=type(err).__name__)
            return self._gen

    def status_snapshot(self, *, owner_uid: str) -> MobileStatusSnapshot:
        _req_owner(owner_uid)
        with self._lock:
            now, p = self._clock_ms(), self._pending
            ps = None
            if p is not None and now < p.expires_at_ms and _eq(p.owner_uid, owner_uid):
                if p.pairing_id is None:
                    snap = self._snap()
                    p.pairing_id = secrets.token_hex(16)
                    self._persist(snap)
                ps = PendingSummary(p.status, p.target_host, p.expires_at_ms, p.client_public, p.installation_name, p.pairing_id)
            bs = tuple(BindingSummary(b.binding_id, b.client_public, b.installation_name, b.status, b.created_at_ms, b.revoked_at_ms) for b in self._bindings if _eq(b.owner_uid, owner_uid))
            return MobileStatusSnapshot(self._gen, ps, bs)

    def create(
        self,
        *,
        owner_uid: str,
        target_host: str,
        ttl_ms: int = PAIRING_TTL_MS,
        exposed_port: int | None = None,
    ) -> CreatedPairing:
        _req_owner(owner_uid)
        _req_pat(target_host, TARGET_HOST_RE, 'targetHost')
        if type(ttl_ms) is not int or ttl_ms <= 0:
            raise _err(_INV, 'ttl_ms must be positive')
        if exposed_port is not None and (type(exposed_port) is not int or exposed_port < 1024 or exposed_port > 65535):
            raise _err(_INV, 'invalid exposedPort')
        with self._lock:
            snap, now = self._snap(), self._clock_ms()
            occupied = {h for t in self._tombstones if t.expires_at_ms > now for h in (t.secret_hash, t.code_secret_hash)}
            if self._pending is not None:
                occupied.update((self._pending.secret_hash, self._pending.code_secret_hash))
            for _ in range(MAX_PAIR_ATTEMPTS):
                secret, short_code = generate_pairing_secret(), generate_short_code()
                secret_hash, code_hash = sha256_hex(secret), sha256_hex(short_code_to_secret(short_code))
                if secret_hash not in occupied and code_hash not in occupied:
                    break
            else:
                raise _err(E.DAEMON_ERROR, 'could not allocate a distinct pairing code')
            pairing_id = secrets.token_hex(16)
            self._tombstone(self._pending, now)
            exp = now + ttl_ms
            self._pending = PendingPairing('PENDING_CONFIRM', target_host, owner_uid, secret_hash, code_hash, now, exp, self._gen, pairing_id=pairing_id)
            if exposed_port is not None:
                self._exposed_port = exposed_port
            self._persist(snap)
            return CreatedPairing(target_host, exp, self._gen, secret, short_code, pairing_id)

    def _requested(self, owner_uid: str, pairing_id: str | None, now: int, snap: _StateSnapshot) -> PendingPairing:
        p = self._pending
        if p is None:
            raise _err(_EXP, 'no pending pairing', 'pairing-expired')
        if not _eq(p.owner_uid, owner_uid) or (pairing_id is not None and p.pairing_id != pairing_id):
            raise _err(_NF, 'pending pairing does not match request')
        if now >= p.expires_at_ms:
            self._expire(now, snap)
        if p.client_public is None or p.installation_name is None:
            raise _err(_NF, 'no installation has requested pairing')
        if pairing_id is not None and p.status != 'PENDING_CONFIRM':
            raise _err(_NF, 'pairing request was already decided')
        return p

    def reject(self, *, owner_uid: str, client_public: str, pairing_id: str) -> None:
        _req_owner(owner_uid)
        _req_pat(client_public, NODEKEY_RE, 'clientPublic')
        _req_pat(pairing_id, _PAIRING_ID_RE, 'pairingId')
        with self._lock:
            snap, now = self._snap(), self._clock_ms()
            p = self._requested(owner_uid, pairing_id, now, snap)
            if p.client_public != client_public:
                raise _err(_NF, 'no matching request awaiting confirmation')
            self._prune(now)
            self._tombstones.append(PairingTombstone(
                p.secret_hash, p.code_secret_hash, p.expires_at_ms, client_public, p.target_host, p.owner_uid,
            ))
            self._pending = None
            self._persist(snap)

    def confirm(
        self, *, owner_uid: str, client_public: str | None = None,
        request_id: str | None = None, pairing_id: str | None = None,
    ) -> ConfirmedPairing:
        _req_owner(owner_uid)
        if (client_public is None) == (request_id is None):
            raise _err(_INV, 'exactly one of clientPublic or requestId is required')
        if pairing_id is not None:
            _req_pat(pairing_id, _PAIRING_ID_RE, 'pairingId')
            if client_public is None:
                raise _err(_INV, 'pairingId requires clientPublic')
        if client_public is not None:
            _req_pat(client_public, NODEKEY_RE, 'clientPublic')
        else:
            _req_pat(request_id, REQUEST_ID_RE, 'requestId')
        with self._lock:
            snap, now = self._snap(), self._clock_ms()
            p = self._requested(owner_uid, pairing_id, now, snap)
            assert p.client_public is not None and p.installation_name is not None
            if client_public is not None and not _eq(p.client_public, client_public):
                raise _err(_NF, 'clientPublic does not match pending request')
            if request_id is not None:
                match_request_id([p.client_public], request_id)
            if p.status != 'CONFIRMED':
                p.status, p.confirmed_at_ms = 'CONFIRMED', now
                self._persist(snap)
            return ConfirmedPairing(p.target_host, p.client_public, p.installation_name, p.expires_at_ms, p.generation)

    def revoke(self, *, owner_uid: str, binding_id: str | None = None, client_public: str | None = None) -> RevokedBinding:
        _req_owner(owner_uid)
        if binding_id is None and client_public is None:
            raise _err(_INV, 'bindingId or clientPublic is required')
        if binding_id is not None and (not isinstance(binding_id, str) or not binding_id):
            raise _err(_INV, 'invalid bindingId')
        if client_public is not None:
            _req_pat(client_public, NODEKEY_RE, 'clientPublic')
        with self._lock:
            matches = [x for x in self._bindings if _eq(x.owner_uid, owner_uid) and (binding_id is None or x.binding_id == binding_id) and (client_public is None or _eq(x.client_public, client_public))]
            if not matches:
                raise _err(_NF, 'mobile binding not found')
            active = [x for x in matches if x.status == 'ACTIVE']
            if active:
                snap, now = self._snap(), self._clock_ms()
                for x in active:
                    x.status, x.revoked_at_ms = 'REVOKED', now
                self._gen += 1
                self._sync_exposed_port(now)
                self._persist(snap)
                target = active[-1]
            else:
                if not self._has_live_access(self._clock_ms()) and self._exposed_port is not None:
                    snap = self._snap()
                    self._exposed_port = None
                    self._persist(snap)
                target = matches[-1]
            return RevokedBinding(target.binding_id, target.client_public, self._gen)

    @staticmethod
    def _matches_secret(p: PendingPairing, secret: str) -> bool:
        c = sha256_hex(secret)
        return hmac.compare_digest(c, p.secret_hash) or hmac.compare_digest(c, p.code_secret_hash)

    @staticmethod
    def _check_env(th: str, secret: str, cp: str, tp: str, eth: str) -> None:
        _req_pat(th, TARGET_HOST_RE, 'targetHost')
        _req_pat(eth, TARGET_HOST_RE, 'expectedTargetHost')
        if not is_valid_pairing_secret(secret):
            raise _err(_INV, 'invalid pairing secret')
        _req_pat(cp, NODEKEY_RE, 'clientPublic')
        _req_pat(tp, NODEKEY_RE, 'tunnel identity')
        if th != eth:
            raise _err(_NF, 'targetHost mismatch', 'target-mismatch')
        if not _eq(cp, tp):
            raise _err(_AUTH, 'tunnel identity mismatch', 'tunnel-mismatch')

    def _begin(
        self, th: str, secret: str, now: int, snap: _StateSnapshot, *, polling_client: str | None = None,
    ) -> PendingPairing:
        p = self._pending
        if not (p is not None and now < p.expires_at_ms and self._matches_secret(p, secret)):
            c, hit = sha256_hex(secret), False
            for x in self._tombstones:
                if x.expires_at_ms > now and (hmac.compare_digest(c, x.secret_hash) or hmac.compare_digest(c, x.code_secret_hash)):
                    if polling_client is not None and x.rejected_client == polling_client and x.rejected_host == th:
                        raise _err(_EXP, 'pairing rejected', 'pairing-rejected')
                    hit = True
            if hit:
                raise _err(_EXP, 'pairing secret invalidated', 'pairing-expired')
        if p is None:
            raise _err(_EXP, 'no active pairing', 'pairing-expired')
        if p.target_host != th:
            raise _err(_NF, 'targetHost mismatch', 'target-mismatch')
        if now >= p.expires_at_ms:
            self._expire(now, snap)
        return p

    def handle_pair_request(
        self, *, target_host: str, secret: str, client_public: str,
        installation_name: str, tunnel_public: str, expected_target_host: str,
    ) -> PairRequestResult:
        try:
            name = validate_installation_name(installation_name)
        except ValueError as err:
            raise _err(_INV, str(err)) from err
        self._check_env(target_host, secret, client_public, tunnel_public, expected_target_host)
        with self._lock:
            snap, now = self._snap(), self._clock_ms()
            p = self._begin(target_host, secret, now, snap)
            if p.attempts >= MAX_PAIR_ATTEMPTS:
                self._tombstone(p, now)
                self._pending = None
                self._sync_exposed_port(now)
                self._persist(snap)
                raise _err(_RL, 'pairing attempt limit exceeded')
            p.attempts += 1
            if not self._matches_secret(p, secret):
                self._persist(snap)
                raise _err(_AUTH, 'pairing secret mismatch', 'pairing-secret')
            if p.client_public is not None:
                self._persist(snap)
                if not _eq(p.client_public, client_public):
                    raise _err(_AUTH, 'pairing already claimed by another installation', 'tunnel-mismatch')
                return PairRequestResult('pending', p.expires_at_ms, p.generation)
            p.client_public, p.installation_name, p.requested_at_ms = client_public, name, now
            self._persist(snap)
            return PairRequestResult('pending', p.expires_at_ms, p.generation)

    def handle_pair_status(
        self, *, target_host: str, secret: str, client_public: str,
        tunnel_public: str, expected_target_host: str,
    ) -> PairStatusResult:
        self._check_env(target_host, secret, client_public, tunnel_public, expected_target_host)
        with self._lock:
            snap, now = self._snap(), self._clock_ms()
            p = self._begin(target_host, secret, now, snap, polling_client=client_public)
            if p.status_polls >= MAX_PAIR_STATUS_POLLS:
                raise _err(_RL, 'pairing status poll limit exceeded')
            if not self._matches_secret(p, secret):
                p.status_polls += 1
                self._persist(snap)
                raise _err(_AUTH, 'pairing secret mismatch', 'pairing-secret')
            if p.status == 'PENDING_CONFIRM':
                p.status_polls += 1
                self._persist(snap)
                return PairStatusResult('pending', p.generation, p.expires_at_ms)
            if p.client_public is None or not _eq(p.client_public, client_public):
                raise _err(_AUTH, 'pairing confirmed for a different tunnel identity', 'tunnel-mismatch')
            bearer = generate_bearer()
            for x in self._bindings:
                if x.status == 'ACTIVE' and _eq(x.owner_uid, p.owner_uid) and _eq(x.client_public, p.client_public):
                    x.status, x.revoked_at_ms = 'REVOKED', now
            self._gen += 1
            b = MobileBinding(
                f'mb_{secrets.token_urlsafe(12)}', 'ACTIVE', p.target_host, p.owner_uid,
                p.client_public, p.installation_name or '', sha256_hex(bearer), self._gen, now,
            )
            self._bindings.append(b)
            self._tombstone(p, now)
            self._pending = None
            self._persist(snap)
            return PairStatusResult('confirmed', b.generation, p.expires_at_ms, bearer, b.binding_id)

    def authenticate_bearer(
        self, *, bearer: str, tunnel_public: str, current_owner_uid: str, expected_target_host: str,
    ) -> MobileBinding:
        _req_owner(current_owner_uid, 'currentOwnerUid')
        _req_pat(expected_target_host, TARGET_HOST_RE, 'expectedTargetHost')
        if not isinstance(bearer, str) or not BEARER_RE.fullmatch(bearer):
            raise _err(_AUTH, 'unknown bearer', 'binding-unknown')
        if not isinstance(tunnel_public, str) or not NODEKEY_RE.fullmatch(tunnel_public):
            raise _err(_AUTH, 'tunnel mismatch', 'tunnel-mismatch')
        cand = sha256_hex(bearer)
        with self._lock:
            matched: MobileBinding | None = None
            for x in self._bindings:
                if hmac.compare_digest(x.bearer_hash, cand):
                    matched = x
            if matched is None:
                raise _err(_AUTH, 'unknown binding', 'binding-unknown')
            if matched.status != 'ACTIVE':
                raise _err(_AUTH, 'binding revoked', 'binding-revoked')
            if matched.target_host != expected_target_host:
                raise _err(_NF, 'targetHost mismatch', 'target-mismatch')
            if not _eq(matched.client_public, tunnel_public):
                raise _err(_AUTH, 'tunnel mismatch', 'tunnel-mismatch')
            if not _eq(matched.owner_uid, current_owner_uid):
                raise _err(_AUTH, 'serving owner changed', 'owner-changed')
            return replace(matched, generation=self._gen)
