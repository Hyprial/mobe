"""Consumer-owned application port for worker relay dispatch."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class WorkerRelayPort(Protocol):
    """Dispatch an envelope through the existing worker relay authority."""

    def dispatch_worker_relay(self, params: Mapping[str, Any]) -> Any: ...


__all__ = ["WorkerRelayPort"]
