"""actor_preserved_daemon_channel: route custody scenarios.

Decisions (S9-A, the legacy ``session.*`` IPC methods are deleted):
- The slow refresh, late refresh receipt, register overload and refresh
  takeover tests went with ``session.register``, ``session.refresh`` and
  ``session.heartbeat``: each one drove its route work through those methods.
- The headless lifecycle route test keeps the old session's route cleanup;
  the route it cleans up is the ``session:<ref>`` lease
  ``_ensure_interactive_route`` declares, which never needed the register.
"""

from __future__ import annotations
from pathlib import Path
from mobe.kernel import (
    CHANNEL_HEARTBEAT_INTERVAL_SECONDS,
    CHANNEL_LIVENESS_TTL_SECONDS,
)
from mobe.kernel.impl.contracts.channels.channel import (
    CHANNEL_HEARTBEAT_MISS_BUDGET,
    )
from mobe.core.app.correlation.correlation import CorrelationEventRouter
from mobe.core.app.route_registration import (
    RouteRegistrationClient,
    RouteRegistrationIo,
)

from .support import (
    CANONICAL,
    FakeInbox,
    _HeldApplicationRoute,
    _RouteTransport,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
)


def test_channel_liveness_ttl_is_derived_from_heartbeat_miss_budget() -> None:
    assert CHANNEL_HEARTBEAT_INTERVAL_SECONDS == 1.0
    assert CHANNEL_HEARTBEAT_MISS_BUDGET == 6
    assert CHANNEL_LIVENESS_TTL_SECONDS == (
        CHANNEL_HEARTBEAT_INTERVAL_SECONDS * CHANNEL_HEARTBEAT_MISS_BUDGET
    )


def test_headless_lifecycle_route_survives_old_session_cleanup(
    tmp_path: Path,
) -> None:
    from mobe.kernel import HarnessLaunchSpec

    app = application(tmp_path, FakeInbox(pending_message()))
    app._ensure_session_route_coordinator()
    router = CorrelationEventRouter()
    sink = _HeldApplicationRoute(router, CANONICAL)
    io = RouteRegistrationIo(_RouteTransport(), lambda _: lambda _: b"ok", sink,
                             completion_deadline=0.01)
    app._route_registration = io
    app._lifecycle_router = router
    app._routes = RouteRegistrationClient(io, router, timeout=0.01)
    app.handle("agent.create", {"name": "alice"})
    address = official_address(app)
    sink.held_route = address
    app._ensure_interactive_route(address, "session-1")
    app._drop_persona_route(address)
    assert "session:session-1" in app._routes.owners(address)

    headless = app._lifecycle_spec(HarnessLaunchSpec("codex", "alice", True))
    app._settled_route_mutation(
        app._routes,
        operation_id="headless-takeover-route",
        generation=0,
        version=0,
        actor=address,
        owner_lease=f"managed:{address}",
        ensure_spec=headless.route,
    )
    app._close_interactive_route_effect(
        address, "session-1",
        operation_id="old-session-cleanup", generation=0, version=0,
    )
    assert app._routes.owners(address) == (f"managed:{address}",)
