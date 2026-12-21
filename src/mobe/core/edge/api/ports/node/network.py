"""Consumer-owned application port for network-domain operations.

Opened in #1357 slice 8 (#1414): the ``network.*`` edge handlers
(``network.expose``, ``network.unexpose``, ``network.exposures``,
``network.modelGateway``, ``network.peerKey``) call these public members
instead of the private ``_ipc_network_*`` producers that
``DaemonApplication`` inherits from ``_IpcDispatchMixin``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class NetworkPort(Protocol):
    """Typed application surface consumed by network-domain edge handlers."""

    def network_expose(self, params: Mapping[str, Any]) -> Any: ...

    def network_unexpose(self, params: Mapping[str, Any]) -> Any: ...

    def network_exposures(self) -> Any: ...

    def network_model_gateway(self) -> dict[str, object]: ...

    def network_peer_key(self, params: Mapping[str, Any]) -> Any: ...


__all__ = ["NetworkPort"]
