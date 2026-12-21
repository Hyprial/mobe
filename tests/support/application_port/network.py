"""Typed fake base class for edge.api NetworkPort tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeNetworkPort:
    """Typed test double base implementing NetworkPort with NotImplementedError defaults."""

    def network_expose(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("network_expose")

    def network_unexpose(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("network_unexpose")

    def network_exposures(self) -> Any:
        raise NotImplementedError("network_exposures")

    def network_model_gateway(self) -> dict[str, object]:
        raise NotImplementedError("network_model_gateway")

    def network_peer_key(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("network_peer_key")
