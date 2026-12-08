# Decision record (file header; no inline comments by repository rule):
# - Loaded by tests/conftest.py only when MOBE_TURN_GUARD is set, so the
#   default suite pays nothing. observe is the only mode; any other value is
#   a usage error, never a silent no-op. The enforce mode of the prototype is
#   gone (t2dp 2026-12-07, no defensive or unused code): no caller or CI
#   job set it and its raise path had no test.
# - MOBE_TURN_GUARD_DIR is required: every pytest process
#   (xdist controller and workers) writes one JSON report there at session
#   end, named by worker id and pid so shards and workers never collide.
# - One guard per process. The root conftest's pytest_configure can run again
#   in the same process (a test calls it with a stand-in config), so a later
#   configure keeps the installed guard instead of installing a second one.
"""pytest plugin that installs the actor turn guard for one test process."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.support.turn_guard import TurnGuard

ROOT = Path(__file__).resolve().parents[3]
ACTIVE: list[TurnGuardPlugin] = []


class TurnGuardPlugin:
    """Install the guard at configure time and write its report at session end."""

    def __init__(self, out_dir: Path) -> None:
        self.guard = TurnGuard(ROOT)
        self.out_dir = out_dir

    def pytest_sessionfinish(self, session):
        worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.guard.dump(self.out_dir / f"turn-waits-{worker}-{os.getpid()}.json")

    def pytest_unconfigure(self, config):
        self.guard.uninstall()
        ACTIVE.remove(self)


def configure(config) -> None:
    mode = os.environ.get("MOBE_TURN_GUARD", "")
    if not mode:
        return
    if mode != "observe":
        raise pytest.UsageError(f"MOBE_TURN_GUARD must be observe, not {mode!r}")
    out = os.environ.get("MOBE_TURN_GUARD_DIR", "")
    if not out:
        raise pytest.UsageError("MOBE_TURN_GUARD=observe requires MOBE_TURN_GUARD_DIR")
    if ACTIVE:
        return
    plugin = TurnGuardPlugin(Path(out))
    plugin.guard.install()
    ACTIVE.append(plugin)
    config.pluginmanager.register(plugin, "mobe-turn-guard")
