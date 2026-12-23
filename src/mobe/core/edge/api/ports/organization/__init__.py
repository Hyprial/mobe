"""Application capabilities consumed by org, OrgFS, and status handlers.

The method names differ from edge handlers so the network reachability check
can resolve call sites by short name.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from mobe.kernel import MethodError


class OrgRequestService(Protocol):
    def address(self, org: str) -> dict[str, Any]: ...

    def set_policy(self, org: str, accept: bool) -> dict[str, Any] | None: ...

    def request(
        self, address: str, *, deadline_seconds: float, declared_errors: tuple[MethodError, ...]
    ) -> dict[str, Any]: ...


@runtime_checkable
class OrgPort(Protocol):
    """Typed application surface for the organization request catalog."""

    @property
    def fetch_org_context(self) -> Callable[[dict[str, Any]], dict[str, Any]] | None: ...

    @property
    def publish_org_context(self) -> Callable[[], dict[str, Any]] | None: ...

    @property
    def list_hosts(self) -> Callable[[dict[str, Any]], dict[str, Any]] | None: ...

    @property
    def read_top_snapshot(self) -> Callable[[], dict[str, Any]] | None: ...

    @property
    def org_request_admission(self) -> OrgRequestService | None: ...

    def inspect_top_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]: ...

    def dispatch_orgfs(
        self, method: str, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> Any: ...


__all__ = ["OrgPort", "OrgRequestService"]
