"""Channel liveness constants and presence for actors no heartbeat gates.

Decisions:
- S9 removed ``session.register``, ``session.heartbeat`` and
  ``session.refresh``.  The cases that pinned their channel lease, telemetry
  projection in ``ps`` (a row only a register wrote), heartbeat expiry and
  renewal, and the heartbeat/expiry race left with them.
"""

from __future__ import annotations

from pathlib import Path
from mobe.kernel import CHANNEL_HEARTBEAT_INTERVAL_SECONDS, CHANNEL_LIVENESS_TTL_SECONDS
from mobe.kernel.impl.contracts.channels.channel import CHANNEL_HEARTBEAT_MISS_BUDGET
from mobe.core.app.application import _LocalPresence
from mobe.core.app.application.actors.sessions.routes import _INTERACTIVE_HEARTBEAT_TTL_SECONDS

from ..support import (
    FakeInbox,
    _FakeLivelinessDirectory,
    _close_application_domains as _close_application_domains,
    application,
    pending_message,
)


def test_channel_liveness_ttl_is_derived_from_heartbeat_miss_budget() -> None:
    assert CHANNEL_HEARTBEAT_INTERVAL_SECONDS == 1.0
    assert CHANNEL_HEARTBEAT_MISS_BUDGET == 6
    assert CHANNEL_LIVENESS_TTL_SECONDS == (
        CHANNEL_HEARTBEAT_INTERVAL_SECONDS * CHANNEL_HEARTBEAT_MISS_BUDGET
    )


def test_non_interactive_online_actor_is_not_heartbeat_gated(
    tmp_path: Path,
) -> None:
    """A daemon-managed harness worker or a genuinely remote peer's raw zenoh
    token really does track that other process's own session (see
    `_reconcile_harness_actors`) -- these must keep reporting online exactly
    as before, with no heartbeat required, since they were never the actors
    `_ensure_interactive_route` registers on the daemon's own behalf."""

    app = application(tmp_path, FakeInbox(pending_message()))
    directory = _FakeLivelinessDirectory()
    directory.add("agent:owner:host:remote-peer")
    app._presence = _LocalPresence(  # type: ignore[assignment]
        directory, app.node_id, interactive_liveness=app._interactive_actor_liveness
    )
    clock = {"now": 0.0}
    app._clock = lambda: clock["now"]  # type: ignore[assignment]

    clock["now"] += _INTERACTIVE_HEARTBEAT_TTL_SECONDS * 10

    assert app._presence.actor_online("agent:owner:host:remote-peer") is True
    assert "agent:owner:host:remote-peer" in app._presence.online_actors()
