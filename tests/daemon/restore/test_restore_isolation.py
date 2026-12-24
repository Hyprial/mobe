"""A daemon start restores each persisted headless record on its own.

Two pi agents are seeded from the current desired-state schema in an isolated
home; the daemon is a real subprocess and both pi workers use the repository's
existing protocol double. A clean start reports no recovery failure, and a
``failed`` row stays offline after the reconcile barrier opens.

S9 layer F (2026-12-09) deleted the interactive_sessions table. The two cases
that seeded a conflicting interactive-session record (the 2026-09-13
production shape) and asserted ``agent.recovery.cleaned`` / ``failed`` and
``recoveryStatus`` are removed: no session row is persisted, normalized or
recovered any more.

Every Agent of this kind runs in a terminal now, and the isolated daemon has no
terminal host.  That the restore took only the ``running`` row is read from the
daemon's own record of the round, not from a running program.
"""

from __future__ import annotations

from tests.support.runtime._tmp import mobe_test_tmp_root

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore

from mobe.kernel import HarnessLaunchSpec
from mobe.kernel import StateDatabase
from tests.daemon.channels.mcp.lifecycle.test_mcp_channel_owner_migration_e2e import IsolatedHarness


OWNER = "restore-owner"
CONFLICT = "conflict"
HEALTHY = "healthy"


def _seed_desired_state(
    harness: IsolatedHarness,
    *,
    failed: frozenset[str] = frozenset(),
) -> None:
    fake_pi = Path(__file__).resolve().parents[3] / 'tests/fixtures/harnesses/fake_pi_rpc.py'
    command = (sys.executable, str(fake_pi))
    store = DesiredStateStore(
        harness.state / "desired-state.json",
        state_db=StateDatabase(harness.state / "lifecycle-operations.sqlite3"),
    )
    store.save(
        DesiredState(
            harnesses=tuple(
                HarnessLaunchSpec(
                    harness="pi",
                    name=name,
                    headless=True,
                    cwd=str(harness.root),
                    session_ref="fake",
                    command=command,
                    status="failed" if name in failed else "running",
                )
                for name in (CONFLICT, HEALTHY)
            ),
        )
    )


def _daemon_events(harness: IsolatedHarness) -> list[dict[str, Any]]:
    log = harness.state / "logs" / "daemon.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()]


def _start_fixture(
    *,
    failed: frozenset[str] = frozenset(),
) -> tuple[IsolatedHarness, Path]:
    root = Path(tempfile.mkdtemp(dir=mobe_test_tmp_root(), prefix="mobe-restore-isolation-"))
    harness = IsolatedHarness(root)
    harness.environment.update(
        {
            "FAKE_PI_MODE": "settled",
            "MOBE_DAEMON_KEEPALIVE_DURATION": "0.1",
        }
    )
    harness.write_owner(OWNER)
    _seed_desired_state(harness, failed=failed)
    return harness, root


def _stop_fixture(harness: IsolatedHarness, root: Path) -> None:
    try:
        for name in (CONFLICT, HEALTHY):
            try:
                harness.ipc("down", {"name": name, "provider": "pi"})
            except Exception:  # noqa: BLE001 - cleanup must not mask the proof
                pass
        if harness.daemon is not None:
            harness.stop_daemon()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_recovery_without_a_conflict_is_a_clean_noop() -> None:
    harness, root = _start_fixture()
    try:
        harness.start_daemon()

        status = harness.ipc("ps", {})
        events = _daemon_events(harness)
        agents = {item["actor"]: item for item in status["agents"]}

        assert all(item.get("event") != "agent.recovery.failed" for item in events)
        assert {CONFLICT, HEALTHY}.issubset(agents)
        assert all(agents[name]["status"] == "online" for name in (CONFLICT, HEALTHY))
        assert all("recoveryStatus" not in agents[name] for name in (CONFLICT, HEALTHY))
        assert status["interactiveSessions"] == []
    finally:
        _stop_fixture(harness, root)


def test_failed_row_stays_offline_after_the_reconcile_barrier_opens() -> None:
    """A ``failed`` row is shown, never auto-retried, even once reconcile runs (I6-2)."""

    harness, root = _start_fixture(failed=frozenset({HEALTHY}))
    try:
        harness.start_daemon()
        deadline = time.monotonic() + 15.0
        while not any(
            item.get("event") == "daemon.ready" for item in _daemon_events(harness)
        ):
            assert time.monotonic() < deadline, "daemon never reported ready"
            time.sleep(0.1)
        settle = time.monotonic() + 8.0
        while time.monotonic() < settle:
            connectors = {
                item["name"]: item for item in harness.ipc("ps", {})["connectors"]
            }
            assert HEALTHY not in connectors
            time.sleep(0.25)

        agents = {item["actor"]: item for item in harness.ipc("ps", {})["agents"]}
        restored, = (
            item for item in _daemon_events(harness)
            if item.get("event") == "harness.recovery.completed"
        )
        assert (restored["attempted"], restored["failed"]) == (1, 0)
        assert agents[CONFLICT]["status"] == "online"
        assert agents[HEALTHY]["status"] == "offline"
    finally:
        _stop_fixture(harness, root)
