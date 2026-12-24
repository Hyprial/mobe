"""Typed fake for mobile pairing, admission, and streaming tests."""

from __future__ import annotations

from mobe.core.edge.api.ports.node.mobile import OpenMobileSubscription

from ..daemon import FakeDaemonServiceReadinessPort


class FakeMobilePort(FakeDaemonServiceReadinessPort):
    owner: str | None = None
    open_subscription: OpenMobileSubscription | None = None

    def is_restore_complete(self) -> bool:
        raise NotImplementedError('is_restore_complete')

    def trusted_owner_uid(self) -> str | None:
        raise NotImplementedError('trusted_owner_uid')

    def mobile_owner_name(self) -> str | None:
        raise NotImplementedError('mobile_owner_name')

    def mobile_access_store(self) -> object:
        raise NotImplementedError('mobile_access_store')

    def mobile_forwarding_server_public(self) -> str | None:
        raise NotImplementedError('mobile_forwarding_server_public')

    def mobile_forwarding_intro(self) -> tuple[str, str] | None:
        raise NotImplementedError('mobile_forwarding_intro')

    def mobile_ingress_target(self) -> str | None:
        raise NotImplementedError('mobile_ingress_target')

    def mobile_expose(self, port: int, target: str, *, unexpose_previous: bool = False) -> None:
        raise NotImplementedError('mobile_expose')

    def mobile_unexpose(self, port: int | None = None) -> None:
        raise NotImplementedError('mobile_unexpose')
