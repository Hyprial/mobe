"""Check one operator-approved route against a trusted installation's current proof."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from secrets import token_hex
from threading import Lock
from time import monotonic

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mobe.core.runtime.harness import external_protocol as protocol

from .installations import Installation


@dataclass(frozen=True, slots=True)
class Subject:
    issuer: str
    uid: str
    owner: str
    device: str
    agent: str
    entity: str
    member: str

    def __post_init__(self):
        if not all(protocol.reference(value) for value in asdict(self).values()):
            raise PermissionError("No local member")

    @property
    def slot(self) -> str:
        return protocol.fingerprint(*asdict(self).values())

    def assignment(self, route, version, key):
        return protocol.Binding(self.owner, self.device, self.agent, self.entity,
                                self.member, version, route, key)


@dataclass(frozen=True, slots=True)
class Intent:
    subject: Subject
    operation: str
    previous: str | None
    source: str
    proposed: protocol.Binding | None
    target: str = "external"
    native: str | None = None


@dataclass(frozen=True, slots=True)
class _Approval:
    intent: Intent
    generation: int
    installation: Installation
    until: float
    wire: bytes = field(repr=False)


def _host(offer, resolve):
    route_fields = ("host", "subject", "context", "authorization")
    required = {"protocol", "capabilities", "execution", *route_fields}
    if (not isinstance(offer, dict) or offer.keys() != required
            or offer["protocol"] != protocol.PROTOCOL or not protocol.reference(offer["execution"])
            or type(offer["capabilities"]) is not list or len(offer["capabilities"]) > 32
            or not all(protocol.reference(name) for name in offer["capabilities"])
            or not protocol.REQUIRED.issubset(offer["capabilities"])):
        raise PermissionError("Unsupported host")
    try:
        route = protocol.HostRoute(*(offer[name] for name in route_fields))
    except ValueError:
        raise PermissionError("Invalid host identity") from None
    return route, resolve(route.host)


class Offers:
    def __init__(self, resolve: Callable[[str], Installation | bytes | None] | None = None, *, clock=monotonic):
        self.resolve = resolve
        self._clock = clock
        self._pending = {}
        self._lock = Lock()

    def installation(self, host: str) -> Installation:
        current = self.resolve(host) if self.resolve is not None else None
        if type(current) is bytes:
            current = Installation(current, 0)
        if not isinstance(current, Installation) or type(current.key) is not bytes or len(current.key) != 32:
            raise PermissionError("No verified installation")
        return current

    def prepare(self, subject, proposal, *, operation, version, login, source):
        protocol.Call.parse("open", operation, {})
        if (not protocol.reference(source) or (version is not None and not protocol.reference(version))
                or type(login) is not int or login < 1):
            raise PermissionError("Missing source")
        route, installed = _host(proposal, self.installation)
        key = installed.key
        proposed = subject.assignment(route, token_hex(16), key)
        intent = Intent(subject, operation, version, source, proposed)
        nonce = token_hex(32)
        proof = protocol.wire_bytes({
            "purpose": "confirm", "protocol": protocol.PROTOCOL,
            "requires": sorted(protocol.REQUIRED), **asdict(route),
            "execution": proposal["execution"], "operation": operation, "nonce": nonce,
            "issuer": subject.issuer, "account": subject.uid, "owner": subject.owner, "device": subject.device,
            "agent": subject.agent, "entity": subject.entity, "member": subject.member,
            "source": source, "expectedVersion": version, "binding": proposed.version,
        })
        with self._lock:
            now = self._clock()
            self._pending = {k: v for k, v in self._pending.items() if v.until > now}
            if len(self._pending) >= 64:
                raise PermissionError("Too many open confirmations")
            self._pending[nonce] = _Approval(intent, login, installed, now + 120, proof)
        return {"approval": nonce, "challenge": b64encode(proof).decode(),
                "fingerprint": sha256(key).hexdigest(), "version": proposed.version}

    def confirm(self, approval, signature, subject, *, operation, login, source):
        if not protocol.reference(approval) or type(login) is not int:
            raise PermissionError("Invalid approval")
        with self._lock:
            item = self._pending.pop(approval, None)
        if not item or not 0 < item.until - self._clock() <= 120:
            raise PermissionError("No current approval")
        intent = item.intent
        proposed = intent.proposed
        if (intent.subject != subject or intent.source != source or intent.operation != operation
                or item.generation != login or proposed is None
                or self.installation(proposed.route.host) != item.installation):
            raise PermissionError("Member, host or login changed")
        try:
            Ed25519PublicKey.from_public_bytes(proposed.public_key).verify(signature, item.wire)
        except (InvalidSignature, ValueError, TypeError):
            raise PermissionError("Host did not confirm route") from None
        return intent
