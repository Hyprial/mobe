"""Retention follows edits committed by the holder and flushed to its Agent document.

The registrar seeds member rules in revision two. A local edit keeps these
rules and the device parameter. Verify both the stored document and the
retention applied to subsequent messages, independently of the pass thread.
"""

from __future__ import annotations

from typing import Any

from mobe.core.domain.cells.params import DELIVERY_BODY_RETENTION_MS
from mobe.core.domain.cells.structure import CELL_MEMBERS_PARAM
from mobe.core.app.composition.cells import cell_runtime
from tests.daemon.acceptance.acceptance_support import (
    HOUR_MS,
    OrgCellDocs,
    body_columns,
    boot_like_services,
    send,
)
from tests.support.golden.app import (
    ALPHA,
    BETA,
    OWNER_USER,
    golden_daemon as golden_daemon,
)

RETENTION = DELIVERY_BODY_RETENTION_MS.key


def _settle(runtime: Any) -> None:
    runtime.run_once()


def _edit(runtime: Any, cell: Any, retention: int) -> Any:
    params = {key: cell.param(key) for key in cell.params}
    return runtime.update(cell.cell_id, params={**params, RETENTION: retention}, expect_revision=cell.revision)


def _held_params(runtime: Any, cell: Any) -> Any:
    held = runtime.lookup(cell.cell_id)
    assert held is not None, f"the runtime never read {cell.kind} {cell.cell_id}"
    return held.param(RETENTION), held.revision


def test_body_retention_follows_agent_cell_documents(
    golden_daemon, monkeypatch
) -> None:
    daemon, recorder = boot_like_services(
        golden_daemon(bypass=False, links=False, seed_model_bindings=False),
        monkeypatch,
        crowd=True,
    )
    app = daemon.app
    docs = OrgCellDocs(app)
    first = send(app, OWNER_USER, ALPHA, "default")["messageId"]
    assert recorder.run_once().failed is False
    runtime = cell_runtime(app)
    assert runtime is app._cell_runtime and runtime is not None
    assert body_columns(app)[first]["retentionMs"] == DELIVERY_BODY_RETENTION_MS.default

    _settle(runtime)
    alpha = _edit(runtime, runtime.lookup(app.agents.get("alpha").cell_id), 5 * HOUR_MS)
    _settle(runtime)
    assert _held_params(runtime, alpha) == (5 * HOUR_MS, 3)
    second = send(app, OWNER_USER, ALPHA, "alpha-5h")["messageId"]
    other = send(app, OWNER_USER, BETA, "other-agent")["messageId"]
    assert recorder.run_once().failed is False
    rows = body_columns(app)
    assert rows[second]["retentionMs"] == 5 * HOUR_MS
    assert rows[other]["retentionMs"] == DELIVERY_BODY_RETENTION_MS.default

    alpha = _edit(runtime, alpha, 2 * HOUR_MS)
    _settle(runtime)
    assert _held_params(runtime, alpha) == (2 * HOUR_MS, 4)
    third = send(app, OWNER_USER, ALPHA, "alpha-2h")["messageId"]
    assert recorder.run_once().failed is False
    assert body_columns(app)[third]["retentionMs"] == 2 * HOUR_MS

    alpha = _edit(runtime, alpha, HOUR_MS)
    _settle(runtime)
    stored = docs.stored_params(alpha)
    assert stored[RETENTION] == HOUR_MS
    assert set(stored) == {RETENTION, CELL_MEMBERS_PARAM.key, "agent.device"}
    _settle(runtime)
    fourth = send(app, OWNER_USER, ALPHA, "tighter")["messageId"]
    assert recorder.run_once().failed is False
    rows = body_columns(app)
    assert rows[fourth]["retentionMs"] == HOUR_MS
    assert rows[first]["retentionMs"] == DELIVERY_BODY_RETENTION_MS.default
    assert runtime.dirty() == frozenset(), "the runtime left a cell unflushed"
