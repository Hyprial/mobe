"""Public model provider and user-delivery contracts for runtime callers and adapters."""

from dataclasses import dataclass
from typing import Protocol

from .model_projection import binding_directory, execution_directory, write_settings
from .member_terminal import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from .storage import (
    SpaceAdmissionSnapshot,
    SpaceMember,
    SpaceMembersSnapshot,
    SpaceProtectedDocument,
    SpaceProtectedSection,
    StorageAdmissionPort,
)
from .user_delivery import (
    FencedBeforeAdmission,
    HandoffError,
    ReceivingJournal,
    Registration,
    UserDeliveryIngress,
    UserDeliveryPort,
    UserDeliveryReceipts,
    UserDeliveryRequest,
    UserDeliveryResult,
    UserDeliveryTarget,
    is_user_target,
    optional_receipt_text,
)


PI_CONNECTION_KEY_ENV = "MOBE_PI_CONNECTION_KEY"


class ModelProviderError(RuntimeError):
    """A provider failure identified by a neutral reason without upstream payloads."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ModelExecution:
    model_id: str
    gateway_url: str


class ModelProviderPort(Protocol):
    def list_models(self) -> tuple[str, ...]:
        """Read exact logical IDs without starting the gateway.

        Adapters signal directory failures with ModelProviderError. A local I/O
        failure can also surface as OSError, including TimeoutError.
        """
        ...

    def prepare_model(self, model_id: str) -> ModelExecution:
        """Ensure the gateway is serving this logical ID and return launch inputs."""
        ...


__all__ = [
    "MemberTerminalKey",
    "ObservedTerminal",
    "TerminalEvidence",
    "ModelExecution",
    "binding_directory",
    "execution_directory",
    "write_settings",
    "ModelProviderError",
    "ModelProviderPort",
    "PI_CONNECTION_KEY_ENV",
    "SpaceAdmissionSnapshot",
    "SpaceMember",
    "SpaceMembersSnapshot",
    "SpaceProtectedDocument",
    "SpaceProtectedSection",
    "StorageAdmissionPort",
    "FencedBeforeAdmission",
    "HandoffError",
    "ReceivingJournal",
    "Registration",
    "UserDeliveryIngress",
    "UserDeliveryPort",
    "UserDeliveryReceipts",
    "UserDeliveryRequest",
    "UserDeliveryResult",
    "UserDeliveryTarget",
    "is_user_target",
    "optional_receipt_text",
]
