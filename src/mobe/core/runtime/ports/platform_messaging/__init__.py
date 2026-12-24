"""Outbound platform text messaging port and frozen value contracts (#2308 Step 1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

FailureState = Literal["not-sent", "unknown"]


@dataclass(frozen=True, slots=True)
class ChatTarget:
    native_id: str


@dataclass(frozen=True, slots=True)
class SendRequest:
    operation_id: str
    instance: str
    target: ChatTarget
    text: str


@dataclass(frozen=True, slots=True)
class SendReceipt:
    native_message_id: str


@dataclass(frozen=True, slots=True)
class OperationFailure:
    state: FailureState
    cause: BaseException

    def __post_init__(self) -> None:
        if self.state not in ("not-sent", "unknown"):
            raise ValueError(f"unsupported failure state: {self.state!r}")


class PlatformMessaging(Protocol):
    def send(self, request: SendRequest) -> SendReceipt | OperationFailure: ...


__all__ = ["ChatTarget", "FailureState", "OperationFailure", "PlatformMessaging", "SendReceipt", "SendRequest"]
