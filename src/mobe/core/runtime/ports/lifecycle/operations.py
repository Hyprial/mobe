"""Pure lifecycle operation value vocabulary shared across domain and app."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class LifecycleKind(StrEnum):
    CREATE = "create"
    DEACTIVATE = "deactivate"
    RESUME = "resume"
    REMOVE = "remove"
    TRANSFER = "transfer"


@dataclass(frozen=True, slots=True)
class LifecycleOperation:
    operation_id: str
    kind: LifecycleKind
    target: Any
    source: Any = None
    observed_entity_token: str | None = None
    cleanup_reason: str | None = None

    @classmethod
    def create(cls, operation_id: str, target: Any) -> LifecycleOperation:
        return cls(operation_id, LifecycleKind.CREATE, target)

    @classmethod
    def resume(cls, operation_id: str, target: Any) -> LifecycleOperation:
        """Rebuild runtime effects without creating/destroying the Agent."""
        return cls(operation_id, LifecycleKind.RESUME, target)

    @classmethod
    def remove(
        cls, operation_id: str, target: Any, *, cleanup_reason: str | None = None
    ) -> LifecycleOperation:
        return cls(operation_id, LifecycleKind.REMOVE, target, cleanup_reason=cleanup_reason)

    @classmethod
    def deactivate(
        cls, operation_id: str, target: Any
    ) -> LifecycleOperation:
        """Stop one runtime while preserving the durable Agent entity."""

        return cls(operation_id, LifecycleKind.DEACTIVATE, target)

    @classmethod
    def transfer(
        cls,
        operation_id: str,
        *,
        source: Any,
        target: Any,
    ) -> LifecycleOperation:
        return cls(operation_id, LifecycleKind.TRANSFER, target, source)
