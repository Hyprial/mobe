"""Versioned proofs for an approved, installation-pinned external host."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import re

PROTOCOL = "mobe.external.v1"
REQUIRED = frozenset({"route", "call", "accept", "lookup", "untrusted-content", "invalidate"})
_FIELDS = {
    "open": ((), ()),
    "renew": ((), ()),
    "close": ((), ()),
    "list": ((), ("cursor",)),
    "preview": (("deliveryId",), ()),
    "send": (("to", "message"), ("summary",)),
    "reply": (("deliveryId", "message"), ("summary",)),
    "ack": (("deliveryId",), ()),
    "result": (("operation",), ()),
    "wake": (("deliveryId",), ()),
    "acceptance": (("deliveryId", "status"), ("receipt",)),
}


def wire_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def reference(value: object) -> bool:
    return (type(value) is str and 0 < len(value) <= 256 and value.isprintable()
            and value == value.strip())


def fingerprint(*values: str) -> str:
    return hashlib.sha256(wire_bytes(values)).hexdigest()


@dataclass(frozen=True, slots=True)
class HostRoute:
    host: str
    subject: str
    context: str
    authorization: str

    def __post_init__(self):
        if not all(reference(value) for value in asdict(self).values()):
            raise ValueError("Incomplete host route")

    @property
    def target(self) -> str:
        return fingerprint(self.host, self.subject, self.context)


@dataclass(frozen=True, slots=True)
class Binding:
    """Local user-approved assignment. The peer never supplies its verification key."""

    owner: str
    device: str
    agent: str
    entity: str
    member: str
    version: str
    route: HostRoute
    public_key: bytes = field(repr=False)

    def __post_init__(self):
        if not all(reference(value) for value in (
            self.owner, self.device, self.agent, self.entity, self.member, self.version,
        )) or not isinstance(self.route, HostRoute):
            raise ValueError("Incomplete member binding")
        if type(self.public_key) is not bytes or len(self.public_key) != 32:
            raise ValueError("Missing approved installation key")


@dataclass(frozen=True, slots=True)
class Call:
    action: str
    operation: str
    payload: bytes = field(repr=False)

    @property
    def params(self):
        return json.loads(self.payload)

    @property
    def digest(self):
        return hashlib.sha256(self.payload).hexdigest()

    @classmethod
    def parse(cls, action: str, operation: str, params: dict) -> Call:
        if type(action) is not str or action not in _FIELDS or type(params) is not dict:
            raise PermissionError("Unsupported connector operation")
        if type(operation) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", operation):
            raise PermissionError("Invalid operation reference")
        required, optional = _FIELDS[action]
        if not set(required) <= params.keys() <= set(required + optional):
            raise PermissionError("Invalid connector fields")
        for name, value in params.items():
            if name in {"message", "summary"}:
                if type(value) is not str or not value.strip():
                    raise PermissionError("Empty connector text")
            elif not reference(value):
                raise PermissionError("Invalid connector reference")
        if action == "acceptance" and (
            params["status"] not in {"accepted", "unknown"}
            or (params["status"] == "accepted") != ("receipt" in params)
        ):
            raise PermissionError("Invalid acceptance evidence")
        try:
            return cls(action, operation, wire_bytes(params))
        except UnicodeError:
            raise PermissionError("Invalid text") from None
