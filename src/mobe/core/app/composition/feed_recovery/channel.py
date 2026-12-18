"""Bounded live reads between mutually approved devices on the serving transport."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

from mobe.core.app.composition.cell_delivery.approval import verified_local_registry
from mobe.core.app.composition.cell_delivery.owner import local_signing_identity
from mobe.core.app.composition.cell_delivery.peer import signed_sender_scope
from mobe.core.domain.cells.kinds.user.interface import (
    DeviceRegistry,
    delivery_digest,
    sign_device_proof,
    verify_device_proof,
)
from mobe.core.runtime.ports.interface import HandoffError
from mobe.identity import read_login_generation
from mobe.kernel import DaemonRequestError

_READ = "mobe-feed-read-v1"
_PAGE = "mobe-feed-page-v1"
_MAX_PAGES = 64
_MAX_BYTES = 512 * 1024
_VALID_SECONDS = 30
_REJECT = (ValueError, TypeError, KeyError, RecursionError, OverflowError, OSError, DaemonRequestError, InvalidTag)


def _suite():
    try:
        from cryptography.hazmat.primitives import hpke
    except ImportError as exc:
        raise HandoffError("owner feed encryption unavailable") from exc

    return hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)


def _wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _require(test):
    if not test:
        raise HandoffError("unavailable owner feed exchange")


def _decode(raw, size):
    _require(isinstance(raw, bytes) and 0 < len(raw) <= size)
    value = json.loads(raw)
    _require(isinstance(value, dict))
    return value


@dataclass(frozen=True)
class _Access:
    generation: int
    device: str
    keys: tuple = field(repr=False)
    registry: DeviceRegistry = field(compare=False, repr=False)

    def binding(self, other):
        pairing = self.registry.pairing
        _require(self.registry.identity.home_bound and pairing and pairing.confirmation and other != self.device)
        _require(self.registry.signing_key(self.device, self.keys[0]) == self.keys[1])
        members = []
        for name in sorted([self.device, other]):
            event = self.registry.active_event(name)
            _require(event is not None)
            members.append([name, event.key_id, event.generation])
        return delivery_digest([pairing.fingerprint, self.registry.identity.issuer,
                                self.registry.identity.authority, members])

    def signed(self, body):
        return _wire({"body": body, "proof": sign_device_proof(self.registry, self.device, self.keys, body)})

    def check(self, frame, purpose, peer):
        body = frame["body"]
        _require(isinstance(body, dict) and body.get("purpose") == purpose and isinstance(frame["proof"], dict))
        verify_device_proof(self.registry, peer, frame["proof"], body)
        return body


class FeedChannel:
    """Request all authorized references without putting query filters or text in routing metadata."""

    def __init__(self, app, session, keys, read):
        self.app, self.session, self.keys, self.read = app, session, keys, read
        self.registration = None
        self.lock = threading.Lock()
        self.active = threading.BoundedSemaphore(2)
        self.seen = {}
        self.closed = False

    def _access(self):
        generation = read_login_generation(self.app.mobe_home)
        _require(not self.closed and generation is not None)
        registry = verified_local_registry(self.app, generation)
        device, keys = local_signing_identity(self.app)
        _require(registry.signing_key(device, keys[0]) == keys[1])
        return _Access(generation, device, keys, registry)

    def stamp(self):
        access = self._access()
        members = [access.binding(m.ref) for m in access.registry.members() if m.ref != access.device]
        return delivery_digest([access.generation, access.device, members])

    def peers(self):
        access = self._access()
        return tuple(member.ref for member in access.registry.members() if member.ref != access.device)

    def _key(self, device):
        return f"{self.keys.prefix}/feed-read/{self.keys.encode_identity(device)}"

    def register_feed_reader(self):
        _, _, device = signed_sender_scope(self.app)
        key = self._key(device)
        self.registration = self.session.declare_query_handler(key, self._answer)

    def close(self):
        self.closed = True
        registration, self.registration = self.registration, None
        if registration is not None:
            registration.close()

    def _consume(self, request_id, sent):
        now = int(time.time())
        _require(type(sent) is int and now - _VALID_SECONDS < sent <= now + 3)
        with self.lock:
            self.seen = {k: end for k, end in self.seen.items() if end > now}
            _require(request_id not in self.seen and len(self.seen) < 1024)
            self.seen[request_id] = sent + _VALID_SECONDS

    def _refresh(self, access, peer, binding):
        current = self._access()
        _require(current == access and current.binding(peer) == binding)

    def _answer(self, selector, payload):
        if not self.active.acquire(blocking=False):
            return
        try:
            request = _decode(payload, 4096)
            peer = request["proof"]["device"]
            _require(isinstance(peer, str))
            access = self._access()
            key = self._key(access.device)
            _require(selector == key)
            body = access.check(request, _READ, peer)
            binding = access.binding(peer)
            _require(set(body) == {"purpose", "binding", "to", "sent", "recipient"} and body["binding"] == binding and body["to"] == access.device)
            request_id = delivery_digest(body)
            recipient = X25519PublicKey.from_public_bytes(base64.b64decode(body["recipient"], validate=True))
            self._consume(request_id, body["sent"])
            pages = self.read(peer)
            _require(0 < len(pages) <= _MAX_PAGES)
            for index, page in enumerate(pages):
                self._refresh(access, peer, binding)
                _require(time.time() - body["sent"] < _VALID_SECONDS)
                private = _wire({"index": index, "count": len(pages), "page": page})
                _require(len(private) <= _MAX_BYTES)
                sealed = _suite().encrypt(private, recipient, request_id.encode())
                yield key, access.signed({"purpose": _PAGE, "request": request_id,
                                          "sealed": base64.b64encode(sealed).decode()})
        except _REJECT:
            return
        finally:
            self.active.release()

    def pull(self, peer):
        try:
            access = self._access()
            binding = access.binding(peer)
            key = X25519PrivateKey.generate()
            request = {
                "purpose": _READ, "binding": binding, "to": peer, "sent": int(time.time()),
                "recipient": base64.b64encode(key.public_key().public_bytes_raw()).decode(),
            }
            request_id = delivery_digest(request)
            replies = self.session.query(self._key(peer), access.signed(request), timeout=8.0, all_replies=True)
            _require(0 < len(replies) <= _MAX_PAGES)
            pages = {}
            for reply in replies:
                frame = _decode(reply.payload, 2 * _MAX_BYTES)
                body = access.check(frame, _PAGE, peer)
                _require(body["request"] == request_id)
                sealed = base64.b64decode(body["sealed"], validate=True)
                result = _decode(_suite().decrypt(sealed, key, request_id.encode()), _MAX_BYTES)
                i = result["index"]
                _require(type(i) is int and 0 <= i < len(replies) and i not in pages)
                _require(type(result["count"]) is int and result["count"] == len(replies))
                _require(isinstance(result["page"], dict))
                _require(0 <= time.time() - request["sent"] < _VALID_SECONDS)
                self._refresh(access, peer, binding)
                pages[i] = result["page"]
            return [pages[i] for i in range(len(replies))]
        except _REJECT as exc:
            raise HandoffError("owner feed read incomplete") from exc
