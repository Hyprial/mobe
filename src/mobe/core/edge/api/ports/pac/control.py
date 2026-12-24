"""Consumer-owned application port for PAC writes and GC preview."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class PacControlPort(Protocol):
    def dispatch_pac_write(self, method: str, params: dict[str, Any]) -> dict[str, Any]: ...

    def preview_pac_gc(self) -> dict[str, Any]: ...


__all__ = ["PacControlPort"]
