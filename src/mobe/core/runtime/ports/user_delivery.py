"""Transport-independent requests, receipts and ports for user delivery."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from typing import Protocol, runtime_checkable

from mobe.kernel import AdmissionResult, canonical_user_uri, parse_user_uri

LEGACY_USER_DELIVERY_ABSENT = "LEGACY_USER_DELIVERY_ABSENT"


@dataclass(frozen=True, slots=True)
class UserDeliveryTarget:
    owner: str

    @property
    def uri(self) -> str:
        return canonical_user_uri(self.owner)

    @classmethod
    def parse(cls, value: str) -> UserDeliveryTarget:
        owner = parse_user_uri(value)
        if owner is None:
            if not value.startswith("user:"):
                raise ValueError("user target must start with user:")
            raise ValueError("user target must contain a non-empty owner")
        return cls(owner)


def is_user_target(value: str) -> bool:
    return value.startswith("user:")


@dataclass(frozen=True, slots=True)
class UserDeliveryRequest:
    message_id: str
    idempotency_key: str
    owner: str
    sender: str
    message: str
    conversation_id: str
    attempt_id: str | None = None

    @property
    def operation_key(self) -> str:
        return _digest([self.owner, self.sender, self.idempotency_key])

    @property
    def fingerprint(self) -> str:
        """The immutable request content stored by the handoff journal across transport retries."""
        return _digest(asdict(replace(self, attempt_id=None)))


def _digest(value: object) -> str:
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(wire.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class UserDeliveryResult:
    message_id: str
    accepted: bool
    native_message_id: str | None = None
    duplicate: bool = False
    code: str | None = None
    message: str | None = None
    definitely_not_sent: bool = False


class HandoffError(ValueError):
    """A selection, operation or local journal cannot be used as requested."""


class FencedBeforeAdmission(HandoffError):
    """The original receiver fenced this selection before admitting the operation."""


class ReceivingJournal(Protocol):
    def vote(self, proposal: str, *, evidence: str | None = None, resume: bool = False) -> None: ...
    def permits_local_copy(self, policy: dict, key_id: str) -> bool: ...
    def holds_local_copy(self, policy: dict, key_id: str, *, pairing_fingerprint: str | None = None,
                         accepting: bool = True) -> bool: ...
    def receiving_lineage(self, policy: dict, key_id: str, fingerprint: str) -> list: ...
    def admit(self, policy: dict, operation: str, fingerprint: str, *, local_key_id: str | None = None) -> bool: ...
    def receipt(self, operation: str, fingerprint: str, *, original: dict | None = None) -> dict | None: ...
    def settle(self, operation: str, fingerprint: str, reply: dict) -> None: ...
    def release(self, policy: dict, successor: dict, *, pairing_fingerprint: str | None = None,
                successor_key_id: str | None = None) -> list[list[str]]: ...
    def install(self, policy: dict, rows: list[list[str]], *, local_key_id: str | None = None,
                pairing_fingerprint: str | None = None, lineage=()) -> None: ...


@runtime_checkable
class Registration(Protocol):
    def close(self) -> None: ...


@runtime_checkable
class UserDeliveryPort(Protocol):
    def deliver(self, request: UserDeliveryRequest) -> UserDeliveryResult: ...
    def legacy_receipt(self, request: UserDeliveryRequest) -> UserDeliveryResult | None: ...


class UserDeliveryReceipts(Protocol):
    def by_message_id(self, message_id: str) -> UserDeliveryResult | None: ...
    def get(self, idempotency_key: str) -> UserDeliveryResult | None: ...
    def mark_duplicate(self, idempotency_key: str) -> UserDeliveryResult | None: ...
    def record(self, idempotency_key: str, result: UserDeliveryResult) -> UserDeliveryResult: ...


class UserDeliveryIngress(Protocol):
    def owns(self, owner: str) -> bool: ...
    def status_owns(self, owner: str) -> bool: ...
    def admit(self, request: UserDeliveryRequest) -> AdmissionResult: ...
    def receipt(self, attempt: str, *, sender: str) -> UserDeliveryResult | None: ...
    def receipt_for_key(self, key: str, *, sender: str) -> UserDeliveryResult | None: ...
    def close(self) -> bool: ...


def optional_receipt_text(value: object) -> str | None:
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError("optional value must be a non-empty string")
    return value

__all__ = [
    "HandoffError", "ReceivingJournal", "Registration", "UserDeliveryIngress", "UserDeliveryPort", "UserDeliveryReceipts", "UserDeliveryRequest",
    "UserDeliveryResult", "UserDeliveryTarget", "LEGACY_USER_DELIVERY_ABSENT",
    "is_user_target", "optional_receipt_text",
]
