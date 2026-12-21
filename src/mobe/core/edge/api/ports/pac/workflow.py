"""Consumer-owned application port for workflow-domain operations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class WorkflowPort(Protocol):
    """Typed application surface consumed by workflow-domain edge handlers."""

    def workflow_caller(self, params: Mapping[str, Any]) -> str: ...


__all__ = ["WorkflowPort"]
