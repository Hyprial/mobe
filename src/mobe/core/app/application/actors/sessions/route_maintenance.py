"""Route spec helper used by the Session route mixin."""

from __future__ import annotations

from mobe.core.edge.adapters.transport.network.route_ports import RouteSpec
from mobe.core.edge.adapters.transport.transport import KeySpace


class _SessionRouteMaintenanceMixin:
    @staticmethod
    def _actor_route_spec(actor: str, *, advertise: bool = True) -> RouteSpec:
        keys = KeySpace()
        return RouteSpec(
            route_id=actor,
            liveliness_key=keys.actor_liveliness(actor),
            inbox_key=keys.inbox_all(actor),
            advertise=advertise,
        )
