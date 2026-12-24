"""Daemon port fakes for catalog and lifecycle dispatch tests."""

from __future__ import annotations

from typing import Any

from mobe.core.edge.api.interface import DaemonProxyService


class FakeDaemonServiceReadinessPort:
    inbox_service_ready = False
    lark_service_ready = False


class FakeDaemonPort(FakeDaemonServiceReadinessPort):
    epoch = "epoch-1"
    has_onboarding_host = False
    restore_done = False

    def is_restore_complete(self) -> bool:
        return self.restore_done

    def read_daemon_ping(self, *, catalog_only: bool = False) -> dict[str, Any]:
        raise NotImplementedError("This fake does not serve ping")

    def request_daemon_shutdown(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("This fake does not serve shutdown")


class FakeDaemonProxyPort:
    def __init__(self, daemon_proxy: DaemonProxyService | None = None) -> None:
        self.daemon_proxy = daemon_proxy
