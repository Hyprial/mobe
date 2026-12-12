# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Read-only device key port for the unified tailnet service: reads existing
#   DeviceRecord and Tailcat address without writing records or invoking genkey.
"""Typed read-only local device key and Tailcat address reader."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from mobe.core.runtime.ports import DeviceKeyMaterial
from mobe.identity import address_path, read_device_record


class DeviceKeyReader:
    """Read existing local Tailcat device identity and address for one home."""

    def __init__(
        self,
        home: Path,
        *,
        own_address: Callable[[], str | None] | None = None,
    ) -> None:
        self._home = Path(home)
        self._own_address = own_address

    def read_device_identity(self) -> DeviceKeyMaterial | None:
        record = read_device_record(self._home)
        if record is None:
            return None
        return DeviceKeyMaterial(
            owner=record.owner,
            device_id=record.device_id,
            client_public=record.client_public,
            server_public=record.server_public,
            device_uid=record.device_uid,
            key_generation=record.key_generation,
        )

    def read_own_address(self) -> str | None:
        if self._own_address is not None:
            return self._own_address()
        try:
            return address_path(self._home).read_text("utf-8").strip() or None
        except OSError:
            return None


__all__ = ["DeviceKeyReader"]
