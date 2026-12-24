"""Apply forwarding endpoint changes to the open mesh session.

``forwarding`` decides which endpoints are reachable; this module changes what
the session dials: a new endpoint is added by a redial, and the endpoints of a
detached tailnet are withdrawn.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from mobe.core.app.application.netendpoints.endpoints import (
    prepare_withdrawal_zenoh_connect,
    validate_runtime_zenoh_endpoints,
)
from mobe.core.app.bootstrap.discovery import merge_endpoints

if TYPE_CHECKING:
    from mobe.core.runtime.ports import TransportControl


class ForwardingRedialMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _withdraw_forwarding_connect(
        self,
        tailnet_id: str,
        remaining_forwarding: tuple[str, ...],
        remaining_endpoint_peers: dict[str, str],
    ) -> None:
        """Rebuild the session without the endpoints of a detached tailnet."""

        withdrawal = prepare_withdrawal_zenoh_connect(self, remaining_forwarding)
        if withdrawal is None:
            return
        remaining_forwarding, connect = withdrawal
        transport: TransportControl | None = self._transport
        if transport is None:
            self._forwarding_effective = remaining_forwarding
            self._forwarding_dialed = remaining_forwarding
            self._forwarding_redial_attempted = None
            self.zenoh_connect = connect
            return
        started_at = time.monotonic()
        transport.reconfigure_connect(connect)
        transport.set_endpoint_peers(remaining_endpoint_peers)
        self._forwarding_effective = remaining_forwarding
        self._forwarding_dialed = remaining_forwarding
        self._forwarding_redial_attempted = None
        self.zenoh_connect = connect
        self._log(
            "info",
            "zenoh",
            "zenoh.forwarding.detached",
            tailnetId=tailnet_id,
            action="rebuilt",
            dialed=list(remaining_forwarding),
            connect=len(connect),
            durationMs=int((time.monotonic() - started_at) * 1000),
        )

    def _redial_forwarding(self, current: tuple[str, ...]) -> None:
        """Rebuild the session to dial ``current`` when it names a new endpoint.

        Zenoh fixes its connect set when the session opens, so a peer the
        sidecar mapped later -- or a relaunch that re-mapped every port -- was
        never dialed until a daemon restart (plan §C, step 3). Only a NEW
        endpoint triggers a rebuild: a pure removal (the sidecar died and
        reports nothing) leaves Zenoh retrying a dead port, which is harmless,
        instead of costing two interruptions per sidecar blip. The configured
        and host-tailnet endpoints are recomposed in startup order, so a
        redial never drops them. Each distinct set is attempted once; a failed
        rebuild restores the old session and stays visible as
        ``restartRequired`` until the set changes again.
        """

        dialed = self._forwarding_dialed or ()
        if not set(current) - set(dialed):
            return
        transport = self._transport
        if transport is None or current == self._forwarding_redial_attempted:
            return
        if not validate_runtime_zenoh_endpoints(self, current):
            return
        self._forwarding_redial_attempted = current
        connect = merge_endpoints(
            self._connect_configured, current, self._connect_discovered
        )
        started_at = time.monotonic()
        try:
            transport.reconfigure_connect(connect)
        except Exception as error:  # noqa: BLE001 - the old session is restored
            self._log(
                "warn",
                "zenoh",
                "zenoh.forwarding.redial_failed",
                dialed=list(dialed),
                wanted=list(current),
                detail=str(error)[:300],
            )
            return
        self._forwarding_dialed = current
        self.zenoh_connect = connect
        self._log(
            "info",
            "zenoh",
            "zenoh.forwarding.redialed",
            previous=list(dialed),
            dialed=list(current),
            connect=len(connect),
            durationMs=int((time.monotonic() - started_at) * 1000),
        )
