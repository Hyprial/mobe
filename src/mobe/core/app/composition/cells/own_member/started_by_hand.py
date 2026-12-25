"""Tell member reconcile about a program an operator started.

- Reconcile knows only the programs it launched or adopted.  After a switch
  to another program and back it would go on trusting what it had verified
  for the earlier process (#2993), so the started member is checked again.
- Only a program the document allows is checked: the document names none, or
  names the one that started.  A document that names another program does not
  follow a start by hand.  Checking then would mark the Agent degraded, and an
  additional member would be put back to the document's program, although the
  user has just chosen this one.
- The coordinator is told nothing while the startup barrier is closed, and
  reconcile's own launches (``own_launch_in_progress``) are not checked, so its
  restarts never feed back into a loop.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.app.composition.cells.member_rows import CellReconcileStartBarrier


def nudge_member_reconcile(
    app: Any, actor: str, harness: str | None = None, member: str | None = None
) -> None:
    """Re-run reconcile for *actor*'s agent cell after a launch; never composes or raises."""

    runtime = getattr(app, "_cell_runtime", None)
    coordinator = getattr(app, "_cell_reconcile_coordinator", None)
    if runtime is None or coordinator is None:
        return
    barrier = getattr(app, "_cell_reconcile_barrier", None)
    if isinstance(barrier, CellReconcileStartBarrier) and not barrier.is_open:
        return
    try:
        agent = app.agents.get(actor)
        cell = None if agent is None else runtime.lookup(agent.cell_id)
        if cell is not None:
            in_progress = getattr(
                getattr(app, "_cell_reconcile_effects", None), "own_launch_in_progress", None
            )
            by_reconcile = callable(in_progress) and in_progress(actor)
            ref = str(agent.uri) if member in (None, actor, agent.actor) else member
            checked = not by_reconcile and _document_allows(cell, ref, harness)
            coordinator.on_index((cell,), recheck=(ref,) if checked else ())
    except Exception as error:  # noqa: BLE001 - a nudge never fails the launch
        log = getattr(app, "_log", None)
        if callable(log):
            try:
                log("warn", "cells", "cell.member_reconcile_nudge_failed", actor=actor,
                    errorType=type(error).__name__)
            except Exception:  # noqa: BLE001 - logging never breaks a launch
                pass


def _document_allows(cell: Any, ref: str, harness: str | None) -> bool:
    if harness is None:
        return True
    members = cell.param("cell.members")
    entry = members.get(ref) if isinstance(members, Mapping) else None
    named = entry.get("kind") if isinstance(entry, Mapping) else None
    return named is None or named == harness


__all__ = ["nudge_member_reconcile"]
