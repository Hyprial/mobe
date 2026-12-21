"""Consumer-owned application port for adapter-domain operations."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from mobe.core.edge.api.request_catalog.preview import PreviewRegistry


@runtime_checkable
class AdapterRemoval(Protocol):
    """Narrow removal service surface consumed by adapter removal edge handlers."""

    def error_code(self, error: BaseException) -> str: ...

    def observe(self, name: str) -> Any: ...

    def execute(
        self,
        name: str,
        expected_digest: str | None,
        operation_id: str,
        caller: str,
        confirm: Callable[[str], None],
    ) -> dict[str, Any]: ...


@runtime_checkable
class AdapterPort(Protocol):
    """Typed application surface consumed by adapter-domain edge handlers."""

    @property
    def owner(self) -> str: ...

    @property
    def epoch(self) -> str: ...

    @property
    def adapter_remove_previews(self) -> PreviewRegistry: ...

    def adapter_list(self) -> Any: ...

    def adapter_status(self, params: Mapping[str, Any]) -> Any: ...

    def adapter_start(self, params: Mapping[str, Any]) -> Any: ...

    def adapter_stop(self, params: Mapping[str, Any]) -> Any: ...

    def adapter_reload(self) -> Any: ...

    def adapter_register(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_onboard(
        self,
        params: Mapping[str, Any],
        *,
        action: str,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_routes(
        self,
        params: Mapping[str, Any],
        *,
        action: str,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_routes_send(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_identities_list(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_identities_sync(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_authorization_status(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def adapter_authorization_operation(
        self,
        params: Mapping[str, Any],
        *,
        action: str,
        trusted_message_origin: str | None = None,
    ) -> Any: ...

    def agent_adapter_bindings(self, agent: Any) -> tuple[str, ...]: ...

    def adapter_removal_service(self) -> AdapterRemoval: ...


__all__ = ["AdapterPort", "AdapterRemoval"]
