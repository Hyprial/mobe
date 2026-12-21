"""Typed fake base class for edge.api IdentityPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeIdentityPort:
    """Typed test double base implementing IdentityPort with NotImplementedError defaults."""

    def identity_whoami(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("identity_whoami")

    def admit_owner_device(self, params: Mapping[str, Any], origin: str | None) -> Any:
        raise NotImplementedError("admit_owner_device")

    def local_owner_device_state(self, params: Mapping[str, Any], *, refresh_after_write: bool) -> Any:
        raise NotImplementedError("local_owner_device_state")

    def owner_device_pairing(self, action: str, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("owner_device_pairing")

    def owner_device_receiver(self, action: str, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("owner_device_receiver")
