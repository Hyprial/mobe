# Decisions (owner 2026-12-10, replacing the 2026-09-23 "the timer never
# restarts" rule):
# - After the scheduled run installs a new wheel, the daemon restarts onto it
#   without a person, but only while no agent is working.  "Working" is the
#   existing top.snapshot signal: a row with openTurnStartedAtMs set or a
#   non-zero pendingCount.  No new idle predicate is invented; a malformed
#   open-turn value counts as busy, so it can only delay a restart.  Interactive
#   terminals report no open turn there; that gap is a registered known problem.
# - Busy or unreadable means the restart stays pending; every later successful
#   scheduled run (03:17 / 15:17 local) tries again through this same function,
#   and `mobe daemon upgrade apply` remains the manual override.
# - Installation owns process creation; the CLI only asks whether restart is due.
# - The restart itself is the existing `mobe daemon upgrade apply`, started as a
#   detached process of the newly installed interpreter so it outlives the
#   daemon whose autoupdate child started it.
"""Idle-gated automatic restart onto a version the timer installed."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mobe.kernel import ipc_errors

from mobe.cli.commands.common.pending_restart import _read_pending_restart
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import JsonObject

TOP_TIMEOUT_SECONDS = 10.0


def busy_agents(snapshot: Any) -> list[JsonObject] | None:
    """Rows with an open turn or queued messages; None when the snapshot is unusable."""

    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("actors"), list):
        return None
    busy: list[JsonObject] = []
    for row in snapshot["actors"]:
        if not isinstance(row, dict):
            continue
        open_turn = row.get("openTurnStartedAtMs")
        pending = row.get("pendingCount")
        queued = isinstance(pending, int) and not isinstance(pending, bool) and pending > 0
        if open_turn is not None or queued:
            busy.append(
                {
                    "name": row.get("name"),
                    "openTurnStartedAtMs": open_turn,
                    "pendingCount": pending,
                }
            )
    return busy


def apply_pending_restart_when_idle(spawn_apply: Callable[[], int]) -> JsonObject:
    """Start the pending restart if no agent is working; otherwise leave it pending.

    The installation layer supplies the detached process launcher.
    """
    services = get_services()

    if _read_pending_restart() is None:
        return {"scheduled": False, "reason": "no pending restart"}
    try:
        snapshot = services.runtime.request(
            "top.snapshot", timeout=TOP_TIMEOUT_SECONDS, restore_wait=0.0
        )
    except (services.CliError, ipc_errors.TransientDaemonError) as error:
        return {
            "scheduled": False,
            "reason": f"agent activity unreadable ({error}); the restart stays pending",
        }
    busy = busy_agents(snapshot)
    if busy is None:
        return {
            "scheduled": False,
            "reason": "agent activity unreadable (malformed top.snapshot); the restart stays pending",
        }
    if busy:
        return {
            "scheduled": False,
            "reason": (
                f"{len(busy)} agent(s) have an open turn or queued messages; "
                "the restart stays pending until a later scheduled run"
            ),
            "busy": busy[:20],
        }
    try:
        pid = spawn_apply()
    except OSError as error:
        return {"scheduled": False, "reason": f"could not start the restart: {error}"}
    return {"scheduled": True, "pid": pid, "via": "mobe daemon upgrade apply"}
