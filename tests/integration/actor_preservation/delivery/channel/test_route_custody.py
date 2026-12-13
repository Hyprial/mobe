"""actor_preserved_daemon_channel: route custody scenarios.

Decisions (S9-A, the legacy ``session.*`` IPC methods are deleted):
- The slow refresh, late refresh receipt, register overload and refresh
  takeover tests went with ``session.register``, ``session.refresh`` and
  ``session.heartbeat``: each one drove its route work through those methods.
- S9 layer F (2026-12-09) deleted the ``session:<ref>`` interactive route
  lease and its declare/close effects, so the headless lifecycle route test
  that cleaned up an old session lease is removed: no such lease can exist.
"""

from __future__ import annotations
from mobe.kernel import (
    CHANNEL_HEARTBEAT_INTERVAL_SECONDS,
    CHANNEL_LIVENESS_TTL_SECONDS,
)
from mobe.kernel.impl.contracts.channels.channel import (
    CHANNEL_HEARTBEAT_MISS_BUDGET,
    )

from .support import (
    _close_application_domains as _close_application_domains,
)


def test_channel_liveness_ttl_is_derived_from_heartbeat_miss_budget() -> None:
    assert CHANNEL_HEARTBEAT_INTERVAL_SECONDS == 1.0
    assert CHANNEL_HEARTBEAT_MISS_BUDGET == 6
    assert CHANNEL_LIVENESS_TTL_SECONDS == (
        CHANNEL_HEARTBEAT_INTERVAL_SECONDS * CHANNEL_HEARTBEAT_MISS_BUDGET
    )


