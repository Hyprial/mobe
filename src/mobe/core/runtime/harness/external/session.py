"""Daemon-side single-connection state. All times are local monotonic seconds."""

from dataclasses import asdict
import secrets
from threading import RLock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mobe.core.runtime.ports import external_wire
from .protocol import Binding, Call, PROTOCOL, REQUIRED, reference, wire_bytes

LEASE_SECONDS = external_wire.LEASE_SECONDS
RENEW_SECONDS = 10
PROOF_SECONDS = external_wire.PROOF_SECONDS


class Session:
    """The transport binds one instance to one verified terminal and host connection."""

    def __init__(self, binding: Binding, *, launch: str, epoch: str, execution: str):
        if not all(reference(value) for value in (launch, epoch, execution)):
            raise PermissionError("Missing execution context")
        self.binding = binding
        self.launch = launch
        self.epoch = epoch
        self.execution = execution
        self.connection = secrets.token_hex(16)
        self._key = Ed25519PublicKey.from_public_bytes(binding.public_key)
        self._pending: tuple[Call, bytes, float] | None = None
        self._expiry: float | None = None
        self._closed = False
        self._lock = RLock()

    @property
    def closed(self):
        with self._lock:
            return self._closed

    def close(self):
        with self._lock:
            self._closed = True
            self._pending = None

    def live(self, *, now: float) -> bool:
        with self._lock:
            if self._closed or self._expiry is None:
                return False
            if not self._expiry - LEASE_SECONDS <= now < self._expiry:
                self.close()
                return False
            return True

    def current(self, binding: Binding | None, *, launch: str, epoch: str, now: float) -> bool:
        with self._lock:
            if (self.binding, self.launch, self.epoch) != (binding, launch, epoch):
                self.close()
            return self.live(now=now)

    def _require(self, action: str, now: float):
        if self._closed or (action == "open" and self._expiry is not None) or (
            action != "open" and not self.live(now=now)
        ):
            self.close()
            raise PermissionError("No current host session")

    def challenge(self, action: str, operation: str, params: dict, *, now: float) -> bytes:
        call = Call.parse(action, operation, params)
        with self._lock:
            self._require(call.action, now)
            if self._pending:
                self.close()
                raise PermissionError("Unfinished challenge")
            binding = self.binding
            data = wire_bytes({
                "protocol": PROTOCOL, "requires": sorted(REQUIRED), **asdict(binding.route),
                "owner": binding.owner, "device": binding.device, "agent": binding.agent,
                "entity": binding.entity, "member": binding.member, "binding": binding.version,
                "epoch": self.epoch, "launch": self.launch, "execution": self.execution,
                "connection": self.connection, "nonce": secrets.token_hex(32),
                "action": call.action, "operation": call.operation, "digest": call.digest,
            })
            self._pending = call, data, now
            return data

    def verify(self, signature: bytes, *, now: float) -> Call:
        with self._lock:
            pending, self._pending = self._pending, None
            if pending is None or not 0 <= now - pending[2] < PROOF_SECONDS:
                self.close()
                raise PermissionError("Missing or expired challenge")
            call, data, _ = pending
            self._require(call.action, now)
            try:
                self._key.verify(signature, data)
            except (InvalidSignature, TypeError, ValueError):
                self.close()
                raise PermissionError("Host proof refused") from None
            if call.action in {"open", "renew"}:
                self._expiry = now + LEASE_SECONDS
            elif call.action == "close":
                self.close()
            return call
