"""Tests for PR-B interactive cell admission before inbox acquisition.

Decision (S9-A, the legacy ``session.*`` IPC methods are deleted): the gate
acted on stored ``interactive_sessions`` rows (SESSION origin claimants).
Decision (S9 layer F, 2026-12-09): that table is deleted.  A member's
``sessionRef`` classifies as a worker-ref claimant and any other ref is
refused by the session fence first, so no caller reaches the interactive
gate through ``message.pending.list`` any more; the cases that drove it that
way were deleted.  The steer and real-port cases below call the cell
delivery port directly and are unchanged.
"""

from __future__ import annotations

from dataclasses import replace
import time
from pathlib import Path

import pytest

from mobe.core.domain.cells.actor import CellActorSnapshot, CellActorState
from mobe.core.domain.cells.runtime import create_cell_cache
from mobe.core.app.composition.cell_delivery import compose_headless_cell_delivery
from mobe.core.app.composition.cell_delivery.headless import HeadlessCellDelivery
from mobe.core.domain.cells.actor.contracts import CellDispatchStamp
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from tests.daemon.cells.runtime.cell_runtime_support import ALICE
from tests.daemon.composition.cells.test_cell_runtime_wiring import (
    _Agents,
    _agent,
    _app_with_actors,
)
from tests.daemon.composition.cell_delivery.test_real_port import _attached_earlier


def _snapshot(
    *,
    cell_id: str = "c.alpha",
    epoch: str = "ce-1",
    state: CellActorState = CellActorState.ACTIVE,
    entry_member: str | None = None,
    effective_revision: int = 3,
) -> CellActorSnapshot:
    return CellActorSnapshot(
        cell_id=cell_id,
        epoch=epoch,
        revision=effective_revision,
        effective_revision=effective_revision,
        entry_member=entry_member,
        state=state,
    )


def test_interactive_or_headless_steer_does_not_reselect_entry() -> None:
    reads: list[str] = []

    def snapshot_of(_cell_id: str) -> CellActorSnapshot:
        reads.append(_cell_id)
        return _snapshot(
            cell_id="c.alpha",
            state=CellActorState.ACTIVE,
            entry_member="agent:op:node-1:other",
            effective_revision=99,
        )

    port = HeadlessCellDelivery(lambda _w: "c.alpha", snapshot_of)
    stamp = CellDispatchStamp(
        "c.alpha", "agent:op:node-1:alpha", "ce-1", 3, ("m1",)
    )
    envelope = port.steer_envelope(stamp, "m1")
    assert envelope is not None
    assert envelope.stamp.member == "agent:op:node-1:alpha"
    assert envelope.stamp.revision == 3
    assert reads == []


def test_real_port_interactive_admission_matches_canonical_uri_and_entry(
    tmp_path: Path,
) -> None:
    attached = _attached_earlier("ext-attached", attached=True)
    detached = _attached_earlier("ext-detached", attached=False)
    memberless = replace(_agent("mobe-user"), capabilities={"template": "user"})
    app = _app_with_actors(tmp_path, _Agents(attached, detached, memberless))
    try:
        port = compose_headless_cell_delivery(app)
        for agent in (attached, detached):
            deadline = time.monotonic() + 10.0
            admitted = None
            while admitted is None and time.monotonic() < deadline:
                admitted = port.interactive_admission(agent.uri)
                if admitted is None:
                    time.sleep(0.05)
            assert admitted is not None
            assert admitted.cell_id == agent.cell_id
            assert admitted.member == agent.uri
            assert port.interactive_admission(agent.actor) is None

        deadline = time.monotonic() + 10.0
        settled = False
        while time.monotonic() < deadline:
            runtime = app._cell_runtime
            assert runtime is not None
            cell = runtime.lookup(memberless.cell_id)
            if cell is not None and not cell.members:
                settled = True
                break
            time.sleep(0.05)
        assert settled
        assert port.interactive_admission(memberless.uri) is None
        assert port.interactive_admission("agent:alice:mac:stranger") is None
    finally:
        close_cell_runtime(app)


def test_real_port_defers_on_cache_writer_mismatch_and_recovers_after_cache_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OC1a writer mismatch keeps interactive admission fail-closed until cache archive."""

    import mobe.core.app.composition.cells.wiring as wiring

    worker = _agent("worker")
    state = tmp_path / "state"
    create_cell_cache(
        state / "cells.sqlite3",
        authority=ALICE,
        issuer="",
        writer="user:alice-old",
    )
    app = _app_with_actors(tmp_path, _Agents(worker))
    try:
        port = compose_headless_cell_delivery(app)
        assert getattr(app, "_cell_runtime", None) is None
        assert getattr(app, "_cell_actor_registry", None) is None
        assert "cell.runtime_unavailable" in app.logged
        assert port.interactive_admission(worker.uri) is None

        backup = tmp_path / "cells-backup"
        backup.mkdir()
        for name in ("cells.sqlite3", "cells.sqlite3-wal", "cells.sqlite3-shm"):
            source = state / name
            if source.exists():
                source.rename(backup / name)

        monkeypatch.setattr(wiring, "COMPOSE_RETRY_S", 0.0)
        assert cell_runtime(app) is not None
        deadline = time.monotonic() + 10.0
        admitted = None
        while admitted is None and time.monotonic() < deadline:
            admitted = port.interactive_admission(worker.uri)
            if admitted is None:
                time.sleep(0.05)
        assert admitted is not None
        assert admitted.cell_id == worker.cell_id
        assert admitted.member == worker.uri
    finally:
        close_cell_runtime(app)
