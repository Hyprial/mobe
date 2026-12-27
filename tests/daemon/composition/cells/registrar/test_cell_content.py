"""What wakes the registrar from the cell side, and the counted fallbacks (#1665, §4.3 items 4 to 7)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.composition.cells import agents as module
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.domain.cells.model import CellMember
from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.runtime.layout import cell_path
from tests.daemon.composition.cells.registrar.support import watched
from tests.daemon.composition.cells.test_agent_cell_registration import _Agents, _app, _events
from tests.daemon.composition.cells.test_agent_template_params import _agent

FOUND = module.FALLBACK_EVENT


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    agents = _Agents(_agent("worker"), _agent("ext"), _agent("other"))
    app = _app(tmp_path, agents)
    try:
        assert cell_runtime(app) is not None
        with watched(app, monkeypatch) as work:
            yield app, agents, work
    finally:
        monkeypatch.undo()
        close_cell_runtime(app)


def _arrive(work: Any, cell: Any) -> None:
    fs = work.app._require_orgfs_runtime().facade
    [space] = fs.spaces()
    path = cell_path("agent", cell.cell_id, fs.author)
    row = fs.stat(space.space_id, path)
    fs.write_text(space.space_id, path, encode(cell), expect_version=row.version)
    work.runtime.run_once()


def test_differing_replicas_do_not_wake_the_registrar_during_holder_wait(world):
    _app_, agents, work = world
    agent = agents.get("ext")
    initial = work.runtime.lookup(agent.cell_id)
    for step in (1, 2):
        held = work.runtime.lookup(agent.cell_id)
        foreign = replace(held, members=(CellMember("other", "harness"),),
                          updated_at_ms=held.updated_at_ms + 10_000 * step)
        _arrive(work, foreign)
        assert work.take() == ([], 0)
        back = work.runtime.lookup(agent.cell_id)
        assert back.has_member(agent.uri) and back.revision == initial.revision + 1


def test_a_replica_that_differs_only_in_time_wakes_and_writes_nothing(world):
    _app_, agents, work = world
    held = work.runtime.lookup(agents.get("ext").cell_id)
    _arrive(work, replace(held, updated_at_ms=held.updated_at_ms + 10_000))
    assert work.take() == ([], 0)
    assert work.runtime.lookup(held.cell_id).revision == held.revision


def test_a_changed_document_of_an_ordinary_agent_reconciles_that_agent_only(world):
    _app_, agents, work = world
    held = work.runtime.lookup(agents.get("worker").cell_id)
    params = {key: held.param(key) for key in held.params}
    edited = work.runtime.update(held.cell_id, params={**params, "threads.policy": {"k": 1}})
    assert work.registrar.cells_changed((held.cell_id,)) == 0
    checked, listings = work.take()
    assert set(checked) == {"worker"} and listings == 0
    assert work.runtime.lookup(held.cell_id) == edited


def test_the_registrars_own_multi_step_write_wakes_nothing(world):
    _app_, agents, work = world
    made = _agent("helper", template="user")
    agents.create(made)
    assert work.runtime.lookup(made.cell_id).revision > 1
    assert work.take() == (["helper"], 0)


def test_an_agent_that_landed_without_an_event_is_found_and_counted(world):
    app, agents, work = world
    landed = _agent("landed")
    agents.items.append(landed)
    agents.mutated("worker", changed=False)
    assert work.runtime.lookup(landed.cell_id) is not None
    assert work.registrar.fallbacks == {"agent-set": 1}
    assert _events(app, FOUND) == [{"source": "agent-set", "found": 1, "total": 1}]
    work.take()
    agents.mutated("worker", changed=False)
    assert work.take() == ([], 0)


def test_a_landing_is_found_when_the_next_event_names_another_agent(world):
    _app_, agents, work = world
    landed = _agent("landed")
    agents.items.append(landed)
    agents.create(_agent("named"))
    assert work.runtime.lookup(landed.cell_id) is not None
    assert work.registrar.fallbacks == {"agent-set": 1}


def test_a_changed_event_that_names_nobody_is_counted_even_when_nothing_was_missed(world):
    app, agents, work = world
    agents.mutated()
    assert work.take() == (["ext", "other", "worker"], 1)
    assert _events(app, FOUND) == [{"source": "unnamed", "found": 0, "total": 1}]


def test_an_agent_that_left_costs_one_listing_and_is_not_a_missed_change(world):
    _app_, agents, work = world
    agents.items = [item for item in agents.items if item.actor != "other"]
    agents.mutated("worker", changed=False)
    assert work.take()[1] == 1
    agents.mutated("worker")
    assert work.take() == (["worker"], 0)
    assert work.registrar.fallbacks == {}


def test_a_retry_repeats_only_the_agents_owed(world, monkeypatch):
    _app_, agents, work = world
    real, broken = module.register_agents, [True]

    def register(runtime, items, **kwargs):
        if broken[0]:
            raise RuntimeError("boom")
        return real(runtime, items, **kwargs)

    monkeypatch.setattr(module, "register_agents", register)
    monkeypatch.setattr(module, "RETRY_BASE_S", 0.05)
    later = _agent("later")
    agents.create(later)
    assert work.runtime.lookup(later.cell_id) is None
    broken[0] = False
    work.registrar._retry.join(5.0)
    checked, listings = work.take()
    assert set(checked) == {"later"} and listings == 0
    assert work.runtime.lookup(later.cell_id) is not None
    assert work.registrar._retry is None and work.registrar._owed == set()


def test_a_failed_directory_read_owes_one_full_pass(world, monkeypatch):
    _app_, agents, work = world
    monkeypatch.setattr(module, "RETRY_BASE_S", 0.05)
    monkeypatch.setattr(work.app.agents, "agent_set_revision", lambda: 1 / 0, raising=False)
    landed = _agent("landed")
    agents.create(landed)
    assert work.runtime.lookup(landed.cell_id) is None and work.registrar._owe_all
    monkeypatch.setattr(work.app.agents, "agent_set_revision", lambda: type(agents).agent_set_revision(agents))
    while (retry := work.registrar._retry) is not None:
        retry.join(5.0)
    assert work.runtime.lookup(landed.cell_id) is not None
    assert work.registrar.fallbacks == {"retry": 1}


def test_an_owed_agent_that_is_already_in_step_is_not_retried_again(world, monkeypatch):
    _app_, agents, work = world
    monkeypatch.setattr(module, "RETRY_BASE_S", 0.05)
    with monkeypatch.context() as patch:
        patch.setattr(work.registrar, "_read", lambda _actor: None)
        assert work.registrar.settle("worker") == {"state": "deferred", "revision": None}
        retry = work.registrar._retry
        retry.cancel()
    work.registrar._named(("worker",))
    assert work.registrar._owed == set() and work.registrar._retry is None
