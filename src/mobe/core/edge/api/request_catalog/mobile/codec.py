'''Canonical JSON, intro/pairing payload codecs, and digest helpers for mobile access.

The pairing link is the payload of the pairing QR code (#1478). It carries every intro and
pairing field once, flat, under one-letter keys in a fixed order, so the QR stays small enough
for a terminal. Only the high-entropy QR secret travels in it, never a short code. The format is
a temporary reference until the pairing journey (#1476) settles the QR content question (P2).
'''

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import unicodedata
from urllib.parse import parse_qsl
from dataclasses import dataclass
from typing import Any

WIRE_VERSION = 1
INTRO_KIND = 'mobe-mobile-intro'
PAIRING_KIND = 'mobe-mobile-pairing'
DEFAULT_MOBILE_PORT = 7449
PAIRING_TTL_MS = 300_000
MAX_PAIR_ATTEMPTS = 5
MAX_PAIR_STATUS_POLLS = 60
MAX_SAFE_INT = (1 << 53) - 1

TARGET_HOST_RE = re.compile(r'^h\.[a-z2-7]{26}$')
TAILCAT_ADDRESS_RE = re.compile(r'^tc[A-Za-z0-9_-]+$')
NODEKEY_RE = re.compile(r'^nodekey:[0-9a-f]{64}$')
REQUEST_ID_RE = re.compile(r'^[0-9a-f]{8}$')


def pairing_request_id(client_public: str) -> str:
    '''Return the short id a person types to allow a waiting phone: the first 8 hex digits of its node key.'''
    if not isinstance(client_public, str) or not NODEKEY_RE.match(client_public):
        raise ValueError('invalid clientPublic')
    return client_public[8:16]
QR_SECRET_RE = re.compile(r'^[A-Za-z0-9_-]{43}$')
SHORT_CODE_DIGITS_RE = re.compile(r'^[1-9][0-9]{7}$')
SHORT_SECRET_RE = re.compile(r'^code:[1-9][0-9]{7}$')
BEARER_RE = re.compile(r'^[A-Za-z0-9_-]{43}$')
SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')

_INTRO_KEYS = frozenset({'v', 'kind', 'targetHost', 'address', 'serverPublic', 'port'})
_PAIRING_KEYS = frozenset({'v', 'kind', 'targetHost', 'secret', 'expiresAtMs'})
PAIRING_LINK_PREFIX = 'mobe://pair?'
_LINK_KEYS = ('v', 'h', 'a', 'k', 'p', 's', 'e')


@dataclass(frozen=True, slots=True)
class IntroPayload:
    target_host: str
    address: str
    server_public: str
    port: int = DEFAULT_MOBILE_PORT
    version: int = WIRE_VERSION


@dataclass(frozen=True, slots=True)
class PairingPayload:
    target_host: str
    secret: str
    expires_at_ms: int
    version: int = WIRE_VERSION


def _req_match(value: object, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f'invalid {label}')
    return value


def _req_int(value: object, lo: int, hi: int, label: str) -> int:
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f'invalid {label}')
    return value


def canonical_json_text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def canonical_json_bytes(value: Any) -> bytes:
    return canonical_json_text(value).encode('utf-8')


def sha256_hex(plaintext: str) -> str:
    if not isinstance(plaintext, str):
        raise ValueError('digest input must be a string')
    return hashlib.sha256(plaintext.encode('utf-8')).hexdigest()


def derive_target_host(owner_uid: str, server_public: str) -> str:
    if not isinstance(owner_uid, str) or not owner_uid:
        raise ValueError('ownerUid must be a non-empty string')
    _req_match(server_public, NODEKEY_RE, 'serverPublic')
    digest = hashlib.sha256(owner_uid.encode('utf-8') + b'\x00' + server_public.encode('utf-8')).digest()
    return f'h.{base64.b32encode(digest).decode("ascii").rstrip("=").lower()[:26]}'


def generate_pairing_secret() -> str:
    return secrets.token_urlsafe(32)


def generate_bearer() -> str:
    return secrets.token_urlsafe(32)


def generate_short_code() -> str:
    return str(10_000_000 + secrets.randbelow(90_000_000))


def normalize_short_code(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError('short code must be a string')
    return _req_match(raw.replace(' ', '').replace('-', ''), SHORT_CODE_DIGITS_RE, 'shortCode')


def short_code_to_secret(raw: str) -> str:
    return f'code:{normalize_short_code(raw)}'


def is_valid_pairing_secret(secret: object) -> bool:
    return isinstance(secret, str) and bool(QR_SECRET_RE.fullmatch(secret) or SHORT_SECRET_RE.fullmatch(secret))


def validate_installation_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError('installationName must be a string')
    cleaned = raw.strip()
    if not 1 <= len(cleaned) <= 64:
        raise ValueError('installationName must be 1..64 characters')
    if any(unicodedata.category(c) in ('Cc', 'Cs') for c in cleaned):
        raise ValueError('installationName must not contain control characters')
    return cleaned


def _no_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError('duplicate JSON key')
        out[k] = v
    return out


def _load_obj(raw: str | bytes, keys: frozenset[str], kind: str) -> dict[str, Any]:
    if isinstance(raw, bytes):
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError as err:
            raise ValueError('payload must be valid UTF-8') from err
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError('payload must be a JSON string or UTF-8 bytes')
    try:
        obj = json.loads(text, object_pairs_hook=_no_dup_keys)
    except ValueError as err:
        if 'duplicate JSON key' in str(err):
            raise
        raise ValueError('payload must be valid JSON') from err
    if not isinstance(obj, dict) or set(obj) != keys:
        raise ValueError('payload keys do not match exact schema')
    if type(obj['v']) is not int or obj['v'] != WIRE_VERSION:
        raise ValueError('unsupported payload version')
    if obj['kind'] != kind:
        raise ValueError('invalid payload kind')
    return obj


def encode_intro_code(*, target_host: str, address: str, server_public: str, port: int = DEFAULT_MOBILE_PORT) -> str:
    _req_match(target_host, TARGET_HOST_RE, 'targetHost')
    _req_match(address, TAILCAT_ADDRESS_RE, 'address')
    _req_match(server_public, NODEKEY_RE, 'serverPublic')
    p = _req_int(port, 1024, 65535, 'port')
    return canonical_json_text({'v': WIRE_VERSION, 'kind': INTRO_KIND, 'targetHost': target_host, 'address': address, 'serverPublic': server_public, 'port': p})


def parse_intro_code(raw: str | bytes) -> IntroPayload:
    o = _load_obj(raw, _INTRO_KEYS, INTRO_KIND)
    return IntroPayload(
        target_host=_req_match(o['targetHost'], TARGET_HOST_RE, 'targetHost'),
        address=_req_match(o['address'], TAILCAT_ADDRESS_RE, 'address'),
        server_public=_req_match(o['serverPublic'], NODEKEY_RE, 'serverPublic'),
        port=_req_int(o['port'], 1024, 65535, 'port'),
        version=o['v'],
    )


def encode_pairing_code(*, target_host: str, secret: str, expires_at_ms: int) -> str:
    _req_match(target_host, TARGET_HOST_RE, 'targetHost')
    if not is_valid_pairing_secret(secret):
        raise ValueError('invalid pairing secret')
    exp = _req_int(expires_at_ms, 0, MAX_SAFE_INT, 'expiresAtMs')
    return canonical_json_text({'v': WIRE_VERSION, 'kind': PAIRING_KIND, 'targetHost': target_host, 'secret': secret, 'expiresAtMs': exp})


def parse_pairing_code(raw: str | bytes) -> PairingPayload:
    o = _load_obj(raw, _PAIRING_KEYS, PAIRING_KIND)
    if not is_valid_pairing_secret(o['secret']):
        raise ValueError('invalid pairing secret')
    return PairingPayload(
        target_host=_req_match(o['targetHost'], TARGET_HOST_RE, 'targetHost'),
        secret=o['secret'],
        expires_at_ms=_req_int(o['expiresAtMs'], 0, MAX_SAFE_INT, 'expiresAtMs'),
        version=o['v'],
    )


def encode_pairing_link(*, target_host: str, address: str, server_public: str, port: int, secret: str, expires_at_ms: int) -> str:
    _req_match(target_host, TARGET_HOST_RE, 'targetHost')
    _req_match(address, TAILCAT_ADDRESS_RE, 'address')
    _req_match(server_public, NODEKEY_RE, 'serverPublic')
    _req_match(secret, QR_SECRET_RE, 'secret')
    p = _req_int(port, 1024, 65535, 'port')
    exp = _req_int(expires_at_ms, 0, MAX_SAFE_INT, 'expiresAtMs')
    values = (str(WIRE_VERSION), target_host, address, server_public, str(p), secret, str(exp))
    return PAIRING_LINK_PREFIX + '&'.join(f'{k}={v}' for k, v in zip(_LINK_KEYS, values))


def _link_int(raw: str, lo: int, hi: int, label: str) -> int:
    if not re.fullmatch(r'0|[1-9][0-9]{0,15}', raw):
        raise ValueError(f'invalid {label}')
    return _req_int(int(raw), lo, hi, label)


def parse_pairing_link(raw: str) -> tuple[IntroPayload, PairingPayload]:
    if not isinstance(raw, str) or not raw.startswith(PAIRING_LINK_PREFIX):
        raise ValueError('not a mobe pairing link')
    try:
        pairs = parse_qsl(raw[len(PAIRING_LINK_PREFIX):], keep_blank_values=True, strict_parsing=True)
    except ValueError as err:
        raise ValueError('pairing link query is malformed') from err
    if tuple(k for k, _ in pairs) != _LINK_KEYS:
        raise ValueError('pairing link keys do not match exact schema')
    f = dict(pairs)
    if f['v'] != str(WIRE_VERSION):
        raise ValueError('unsupported pairing link version')
    host = _req_match(f['h'], TARGET_HOST_RE, 'targetHost')
    intro = IntroPayload(
        target_host=host,
        address=_req_match(f['a'], TAILCAT_ADDRESS_RE, 'address'),
        server_public=_req_match(f['k'], NODEKEY_RE, 'serverPublic'),
        port=_link_int(f['p'], 1024, 65535, 'port'),
    )
    pairing = PairingPayload(
        target_host=host,
        secret=_req_match(f['s'], QR_SECRET_RE, 'secret'),
        expires_at_ms=_link_int(f['e'], 0, MAX_SAFE_INT, 'expiresAtMs'),
    )
    return intro, pairing
