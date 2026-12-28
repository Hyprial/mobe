"""#2992: the cell of an Agent attached earlier is brought up to date once the user starts it.

Real golden daemon, production cell runtime.  ``_first_start`` is the record
change a start makes; the cell follows it, also after a failed write, a stale
write, a retired cell or while OrgFS is away.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

import mobe.core.app.composition.cells.agents as registrar_module
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.interface import begin_supervision
from mobe.core.domain.cells.model import CellMember
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.identity import org_space_name
from tests.daemon.acceptance.acceptance_support import (
    Outage,
    attach_cell_orgfs,
    boot_like_services,
    send,
    skip_compose_backoff,
)
from tests.support.golden.app import ORG, OWNER_USER, golden_daemon as golden_daemon
from tests.support.orgfs_fakes.app import join_test_org

WAIT_S = 10.0
MARK = "agent.custody"


def _eventually(predicate: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + WAIT_S
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


def _write(runtime: Any, agent: Any, members: tuple[Any, ...], mark: str | None) -> Any:
    cell = runtime.lookup(agent.cell_id)
    params = {key: cell.param(key) for key in cell.params if key != MARK}
    written = runtime.update(cell.cell_id, members=members, expect_revision=cell.revision,
                             params={**params, **({MARK: mark} if mark else {})})
    runtime.kick()
    return written


def _earlier(app: Any) -> tuple[Any, Any]:
    """The runtime, and the Agent as an earlier version left it after a detach."""

    agent = app.agents.create("ext", capabilities={"custody": "external", "attached": False})
    runtime = cell_runtime(app)
    assert runtime is not None
    _write(runtime, agent, (), "external")
    return runtime, agent


def _in_step(runtime: Any, agent: Any) -> bool:
    cell = runtime.lookup(agent.cell_id)
    return (cell is not None and not cell.retired and MARK not in cell.params
            and cell.members == (CellMember(agent.uri, "harness"),))


def _first_start(app: Any) -> None:
    assert begin_supervision(app.agents, app.agents.get("ext")) is True
    assert begin_supervision(app.agents, app.agents.get("ext")) is False


def _app(golden_daemon: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(registrar_module, "RETRY_BASE_S", 0.05)
    daemon, _recorder = boot_like_services(golden_daemon(bypass=False, links=False), monkeypatch)
    return daemon.app


def test_nothing_is_written_before_the_first_start(golden_daemon, monkeypatch) -> None:
    app = _app(golden_daemon, monkeypatch)
    runtime, agent = _earlier(app)
    left = runtime.lookup(agent.cell_id)
    app._agent_cell_registrar.reconcile()
    app._agent_cell_registrar.cells_changed((agent.cell_id,))
    assert runtime.lookup(agent.cell_id) == left
    _first_start(app)
    assert _eventually(lambda: _in_step(runtime, agent))
    assert runtime.lookup(agent.cell_id).revision == left.revision + 1


def test_a_failed_cell_write_is_healed_without_a_restart(golden_daemon, monkeypatch) -> None:
    app = _app(golden_daemon, monkeypatch)
    runtime, agent = _earlier(app)
    real, failures = runtime.update, {"left": 2}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if failures["left"] > 0:
            failures["left"] -= 1
            raise RuntimeError("transient cell cache failure")
        return real(*args, **kwargs)

    monkeypatch.setattr(runtime, "update", flaky)
    _first_start(app)
    assert _eventually(lambda: _in_step(runtime, agent))
    assert failures["left"] == 0


def test_a_stale_write_by_the_earlier_version_is_repaired(golden_daemon, monkeypatch) -> None:
    app = _app(golden_daemon, monkeypatch)
    runtime, agent = _earlier(app)
    _first_start(app)
    assert _eventually(lambda: _in_step(runtime, agent))
    _write(runtime, agent, (), "external")
    assert _eventually(lambda: _in_step(runtime, agent))


def test_a_retired_cell_gets_a_live_one(golden_daemon, monkeypatch) -> None:
    app = _app(golden_daemon, monkeypatch)
    runtime, agent = _earlier(app)
    gone = runtime.retire(agent.cell_id)
    _first_start(app)
    assert _eventually(lambda: _in_step(runtime, agent))
    assert runtime.lookup(agent.cell_id).revision > gone.revision


@pytest.mark.parametrize(("custody", "mark"), [(None, "external"), ("daemon", "someone")])
def test_a_param_the_earlier_version_did_not_write_is_left_alone(
    golden_daemon, monkeypatch, custody: str | None, mark: str
) -> None:
    app = _app(golden_daemon, monkeypatch)
    agent = app.agents.create("ext", capabilities={"custody": custody} if custody else None)
    runtime = cell_runtime(app)
    left = _write(runtime, agent, runtime.lookup(agent.cell_id).members, mark)
    app._agent_cell_registrar.cells_changed((agent.cell_id,))
    app._agent_cell_registrar.reconcile()
    now = runtime.lookup(agent.cell_id)
    assert now.param(MARK) == mark and now.revision == left.revision


def test_a_first_start_while_orgfs_is_unreachable_reaches_the_cell_later(golden_daemon, monkeypatch) -> None:
    daemon = golden_daemon()
    app = daemon.app
    cells = attach_cell_orgfs(app, monkeypatch)
    runtime, agent = _earlier(app)
    app._agent_cells_detach()
    assert runtime.close()
    app._cell_runtime = None
    outage = Outage(daemon, cells, "space-unreachable")
    outage.down()
    _first_start(app)
    assert cell_runtime(app) is None
    message = str(send(app, OWNER_USER, agent.uri, "down")["messageId"])
    listed = app.handle("message.query", {"actor": agent.uri, "view": "inbox"})["entries"]
    assert [item["messageId"] for item in listed] == [message]

    outage.up()
    skip_compose_backoff(app)
    fresh = cell_runtime(app)
    assert fresh is not None and fresh is not runtime
    assert _eventually(lambda: _in_step(fresh, agent))


def test_a_first_start_while_orgfs_fails_is_kept_here_and_written_later(golden_daemon, monkeypatch) -> None:
    daemon = golden_daemon()
    app = daemon.app
    cells = attach_cell_orgfs(app, monkeypatch)
    join_test_org(app, ORG)
    runtime, agent = _earlier(app)
    runtime.run_once()
    outage = Outage(daemon, cells, "fs-raises")
    outage.down()
    _first_start(app)
    assert _eventually(lambda: _in_step(runtime, agent))
    runtime.run_once()
    assert agent.cell_id in runtime.dirty()

    outage.up()
    runtime.run_once()
    assert agent.cell_id not in runtime.dirty()
    space = next(info for info in cells.inner.spaces() if info.name == org_space_name(ORG))
    content, _version = cells.inner.read_text(
        space.space_id, cell_path("agent", agent.cell_id, cells.inner.author))
    assert MARK not in content and agent.uri in content
