"""Reuse the agent-start inventory fixtures for the snapshot swap tests.

Decision record (KP-234, 2026-12-07)
- The concurrent start test needs the same in-process application and managed
  lifecycle host as the ``agent.start`` inventory tests.  That directory is at
  the seven-file limit, so the tests live here and import its fixtures rather
  than copying them.
"""

from tests.daemon.ipc.contracts.agent.inventory.conftest import (  # noqa: F401
    app,
    lifecycle_host,
    managed_lifecycle,
    pinned_binary,
)
