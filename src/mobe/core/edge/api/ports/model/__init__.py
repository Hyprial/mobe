"""Consumer-owned application port for agent model configuration.

Opened in #1357 (#1414): the ``agent.model.*`` edge handler calls this public
member instead of the private producer inherited by ``DaemonApplication``.
Operator admission still receives the same application object separately; the
preauthorizer reads no application members, so its dependencies do not widen
this port.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ModelConfigurationPort(Protocol):
    """Typed application surface consumed by agent model configuration handlers."""

    def dispatch_model_action(self, action: str, params: Mapping[str, Any]) -> Any: ...


@runtime_checkable
class SecretCatalogPort(Protocol):
    """Read saved model-service metadata for the operator secret catalog."""

    def list_saved_secret_catalog(
        self, *, include_connections: bool
    ) -> tuple[tuple[str, tuple[str, ...], dict[str, dict[str, object]]], ...]: ...


__all__ = ["ModelConfigurationPort", "SecretCatalogPort"]
