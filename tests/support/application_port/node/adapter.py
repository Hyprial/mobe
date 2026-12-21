"""Typed fake base classes for edge.api AdapterPort and AdapterRemoval tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mobe.core.edge.api.ports import AdapterRemoval
    from mobe.core.edge.api.request_catalog.preview import PreviewRegistry


class FakeAdapterRemoval:
    """Typed test double base implementing AdapterRemoval with NotImplementedError defaults."""

    def error_code(self, error: BaseException) -> str:
        raise NotImplementedError("error_code")

    def observe(self, name: str) -> Any:
        raise NotImplementedError("observe")

    def execute(
        self,
        name: str,
        expected_digest: str | None,
        operation_id: str,
        caller: str,
        confirm: Callable[[str], None],
    ) -> dict[str, Any]:
        raise NotImplementedError("execute")


class FakeAdapterPort:
    """Typed test double base implementing AdapterPort with NotImplementedError defaults."""

    owner: str = "owner"
    epoch: str = "epoch"

    @property
    def adapter_remove_previews(self) -> PreviewRegistry:
        raise NotImplementedError("adapter_remove_previews")

    def adapter_list(self) -> Any:
        raise NotImplementedError("adapter_list")

    def adapter_status(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("adapter_status")

    def adapter_start(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("adapter_start")

    def adapter_stop(self, params: Mapping[str, Any]) -> Any:
        raise NotImplementedError("adapter_stop")

    def adapter_reload(self) -> Any:
        raise NotImplementedError("adapter_reload")

    def adapter_register(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_register")

    def adapter_onboard(
        self,
        params: Mapping[str, Any],
        *,
        action: str,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_onboard")

    def adapter_routes(
        self,
        params: Mapping[str, Any],
        *,
        action: str,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_routes")

    def adapter_routes_send(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_routes_send")

    def adapter_identities_list(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_identities_list")

    def adapter_identities_sync(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_identities_sync")

    def adapter_authorization_status(
        self,
        params: Mapping[str, Any],
        *,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_authorization_status")

    def adapter_authorization_operation(
        self,
        params: Mapping[str, Any],
        *,
        action: str,
        trusted_message_origin: str | None = None,
    ) -> Any:
        raise NotImplementedError("adapter_authorization_operation")

    def agent_adapter_bindings(self, agent: Any) -> tuple[str, ...]:
        raise NotImplementedError("agent_adapter_bindings")

    def adapter_removal_service(self) -> AdapterRemoval:
        raise NotImplementedError("adapter_removal_service")


__all__ = ["FakeAdapterPort", "FakeAdapterRemoval"]
