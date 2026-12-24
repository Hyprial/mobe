"""Live daemon facts and operations consumed by the request catalog.

``epoch`` and ``is_restore_complete`` are existing public application members.
The ping and shutdown methods are named differently from the edge handlers so
the network reachability check can resolve call sites by short name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ...request_catalog.onboarding.state import CallContext


class DaemonServiceReadinessPort(Protocol):
    @property
    def inbox_service_ready(self) -> bool: ...

    @property
    def lark_service_ready(self) -> bool: ...


@runtime_checkable
class DaemonPort(DaemonServiceReadinessPort, Protocol):
    @property
    def has_onboarding_host(self) -> bool: ...

    @property
    def epoch(self) -> str: ...

    def is_restore_complete(self) -> bool: ...

    def read_daemon_ping(self, *, catalog_only: bool = False) -> dict[str, Any]: ...

    def request_daemon_shutdown(self, params: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class DaemonProxyService(Protocol):
    def get(self) -> dict[str, Any]: ...

    def set(
        self, *, expected_revision: int, mode: str, no_proxy: list[str], endpoint: str | None = None
    ) -> dict[str, Any]: ...

    def test(self, *, expected_revision: int) -> dict[str, Any]: ...


@runtime_checkable
class DaemonProxyPort(Protocol):
    @property
    def daemon_proxy(self) -> DaemonProxyService | None: ...


@runtime_checkable
class RequestFailureLogPort(Protocol):
    """Record a request failure after the edge has prepared its fields."""

    def record_request_failure(self, level: str, event: str, **fields: Any) -> None: ...


@runtime_checkable
class OnboardingApplicationPort(RequestFailureLogPort, Protocol):
    """Acquire the onboarding service and the context admitted by the application."""

    @property
    def onboarding(self) -> Any: ...

    def onboarding_context(self, *, trusted_message_origin: str | None) -> CallContext: ...
