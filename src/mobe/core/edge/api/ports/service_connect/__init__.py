"""Application operations consumed by the service-connect handlers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ServiceConnectPort(Protocol):
    def dispatch_service_connect(
        self, method: str, params: dict[str, object]
    ) -> dict[str, object]: ...

    def dispatch_service_grants(
        self, method: str, params: dict[str, object]
    ) -> dict[str, object]: ...


__all__ = ["ServiceConnectPort"]
