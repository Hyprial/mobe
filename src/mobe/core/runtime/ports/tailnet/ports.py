# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Declares narrow runtime Protocols for bind, read-only status/projection,
#   create, and typed device-key reading so the composition layer can inject
#   one per-home edge instance with least-privilege capability views.
"""Runtime Protocols for the unified daemon tailnet lifecycle module."""

from __future__ import annotations

from typing import Any, Protocol

from .types import (
    AuthoritySeed,
    Binding,
    CreateReceipt,
    DeviceKeyMaterial,
    MembershipSnapshot,
    Op,
    Scope,
    StatusSelection,
)


class TailnetDeviceKeyPort(Protocol):
    """Read-only port for existing local device keys and Tailcat address."""

    def read_device_identity(self) -> DeviceKeyMaterial | None: ...

    def read_own_address(self) -> str | None: ...


class TailnetBindPort(Protocol):
    """Pure scope-to-binding resolution without sidecar I/O."""

    def bind(self, scope: Scope) -> Binding: ...


class TailnetStatusPort(Protocol):
    """Read-only tailnet observation and derived projections."""

    def status(
        self,
        selection: StatusSelection,
        deadline: float | None = None,
    ) -> MembershipSnapshot: ...

    def candidates(
        self,
        *,
        exclude_tailnet_id: str | None = None,
        tailnet_id: str | None = None,
        deadline: float | None = None,
        best_effort: bool = False,
    ) -> dict[str, str]: ...

    def owner_for_key(
        self,
        key: str,
        *,
        deadline: float | None = None,
    ) -> str | None: ...

    def readiness(
        self,
        *,
        zenoh_active: bool = False,
        orgfs_active: bool = False,
    ) -> dict[str, Any]: ...


class TailnetCreatePort(Protocol):
    """Authority initialization on owned tailnet bindings."""

    def create(
        self,
        target: Binding,
        seed: AuthoritySeed,
        op: Op,
    ) -> CreateReceipt: ...


class TailnetPort(TailnetBindPort, TailnetStatusPort, TailnetCreatePort, Protocol):
    """Combined slice 1 tailnet capability surface injected into org/app callers."""


__all__ = [
    "TailnetBindPort",
    "TailnetCreatePort",
    "TailnetDeviceKeyPort",
    "TailnetPort",
    "TailnetStatusPort",
]
