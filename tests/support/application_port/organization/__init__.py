"""Test doubles for the application capabilities consumed by Org handlers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mobe.core.edge.api.ports.organization import OrgRequestService


class FakeOrgPort:
    fetch_org_context: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    publish_org_context: Callable[[], dict[str, Any]] | None = None
    list_hosts: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    read_top_snapshot: Callable[[], dict[str, Any]] | None = None
    org_request_admission: OrgRequestService | None = None

    def inspect_top_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("inspect_top_snapshot")

    def dispatch_orgfs(
        self, method: str, params: dict[str, Any], *, trusted_origin: str | None = None
    ) -> Any:
        raise NotImplementedError("dispatch_orgfs")
