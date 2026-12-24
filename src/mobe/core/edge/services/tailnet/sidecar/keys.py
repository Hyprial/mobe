# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Read-only device key port for the unified tailnet service: reads existing
#   DeviceRecord and Tailcat address without writing records or invoking genkey.
# - The two move-key operations fix the purpose here, so their caller can hand one content key to another device of
#   the same user and cannot send a message with them.
"""Local public identity, network address and device operations."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import DeviceKeyMaterial
from mobe.identity import address_path, read_device_record

from .rpc import SidecarRpc


class NetworkIdentity(Protocol):
    """Only the public inputs needed by the network adapter."""

    def read_device_identity(self) -> DeviceKeyMaterial | None: ...

    def read_own_address(self) -> str | None: ...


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


class DeviceKeys:
    """Keep local identity readable offline and resolve the active sidecar for every operation."""

    def __init__(self, reader: DeviceKeyReader, *, get_supervisor: Callable[[], Any]) -> None:
        self._reader = reader
        self._rpc = SidecarRpc(get_supervisor=get_supervisor)

    def read_device_identity(self) -> DeviceKeyMaterial | None:
        return self._reader.read_device_identity()

    def set_signing_key(self, device_uid: str, public_key: str, *, deadline: float) -> None:
        params = {"deviceUid": device_uid, "publicKey": public_key}
        if self._rpc.request("signing-key-set", params, deadline=deadline) != params:
            raise ForwardingSidecarError("Invalid signing key response.", code="BAD_REQUEST")

    def dm_seal(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._rpc.request("dm-seal", params, deadline=deadline)

    def dm_open(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._rpc.request("dm-open", params, deadline=deadline)

    def seal_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._rpc.request("dm-seal", {**params, "purpose": "device-move"}, deadline=deadline)

    def open_move_key(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._rpc.request("dm-open", {**params, "purpose": "device-move"}, deadline=deadline)


__all__ = ["DeviceKeyReader", "DeviceKeys", "NetworkIdentity"]
