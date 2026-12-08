"""Fixtures for the member start refusal tests.

Decision record (S9 D, 2026-12-09)
- Reuses the inventory fixtures instead of copying them, so both directories
  build the daemon, the fake PATH and the lifecycle host the same way.
"""

from __future__ import annotations

from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
