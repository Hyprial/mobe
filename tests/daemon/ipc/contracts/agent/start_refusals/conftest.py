"""Fixtures for the member start refusal tests.

Decision record (S9 D, 2026-12-09)
- Reuses the inventory fixtures instead of copying them, so both directories
  build the daemon, the fake PATH and the lifecycle host the same way.
- Provider retirement (2026-12-09): the app here names a user so the cell
  runtime composes and a member can be bound before it starts; otherwise it is
  the inventory app.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from mobe.core.app.composition.cells import close_cell_runtime
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _application
from tests.support.runtime.environment import UNIT_USER_ID


@pytest.fixture
def app():
    with tempfile.TemporaryDirectory(prefix="mobe-start-refusal-") as directory:
        application = _application(Path(directory), user_id=UNIT_USER_ID)
        try:
            yield application
        finally:
            close_cell_runtime(application)
            application._close()
            application._close_home_lease()
