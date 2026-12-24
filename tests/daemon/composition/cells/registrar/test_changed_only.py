"""The registrar handles only the agents an event names (#1665, design S-B §4.3 and §6.3)."""

from __future__ import annotations

import dataclasses

import pytest

from mobe.core.app.composition.cells import agents as module
from mobe.core.domain.cells.model import CellMember
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.daemon.composition.cells.registrar.support import watched
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def app(golden_daemon, monkeypatch):
    app = boot_like_services(golden_daemon(bypass=False, links=False, bound_owner=True), monkeypatch)[0].app
    for index in range(4):
        app.agents.create(f"worker-{index}")
    return app


def test_unchanged_activity_updates_reconcile_nobody_and_list_nothing(app, monkeypatch):
    app.agents.record_activity("worker-0")
    with watched(app, monkeypatch) as work:
        for _ in range(10):
            app.agents.record_activity("worker-0")
        assert work.take() == ([], 0)


def test_one_named_change_reconciles_that_agent_without_a_listing(app, monkeypatch):
    with watched(app, monkeypatch) as work:
        app.agents.save(dataclasses.replace(app.agents.require("worker-1"), model="other-model"))
        assert work.take() == (["worker-1"], 0)


def test_creating_an_agent_reconciles_it_once_and_its_own_write_wakes_nothing(app, monkeypatch):
    with watched(app, monkeypatch) as work:
        made = app.agents.create("later")
        assert work.take() == (["later"], 0)
        assert work.runtime.lookup(made.cell_id) is not None
        app.agents.create("last")
        assert work.take() == (["last"], 0)


def test_commands_without_an_agent_projection_still_name_their_agent(app, monkeypatch):
    agent = app.agents.require("worker-2")
    with watched(app, monkeypatch) as work:
        app.agents.record_session_ref(agent.uri, agent.entity_token, "session-1")
        assert work.take() == (["worker-2"], 0)


def test_a_failing_agent_does_not_widen_the_changes_of_the_others(app, monkeypatch):
    broken = app.agents.require("worker-3")
    with watched(app, monkeypatch) as work:
        real = module.register_agents

        def register(runtime, items, **kwargs):
            if items[0].actor == broken.actor:
                raise RuntimeError("boom")
            return real(runtime, items, **kwargs)

        monkeypatch.setattr(module, "register_agents", register)
        monkeypatch.setattr(module, "RETRY_BASE_S", 3600.0)
        assert work.registrar.settle(broken.actor)["state"] == "deferred"
        work.take()
        for actor in ("worker-0", "worker-1"):
            app.agents.save(dataclasses.replace(app.agents.require(actor), model="other-model"))
            assert work.take() == ([actor], 0)


def test_another_writer_changing_one_cell_reconciles_only_its_agent(app, monkeypatch):
    agent = app.agents.require("worker-1")
    with watched(app, monkeypatch) as work:
        cell = work.runtime.lookup(agent.cell_id)
        work.runtime.update(agent.cell_id, members=(*cell.members, CellMember("extra", "harness")),
                            expect_revision=cell.revision)
        assert work.take() == (["worker-1"], 0)
        assert work.take() == ([], 0)


def test_exclusions_only_wake_runtime(app, monkeypatch):
    agent = app.agents.require("worker-2")
    with watched(app, monkeypatch) as work:
        kicks = []
        monkeypatch.setattr(work.runtime, "kick", lambda: kicks.append(True))
        with monkeypatch.context() as patch:
            patch.setattr(work.registrar, "_lock", None)
            work.registrar.exclusions_changed(agent.agent_id)
        assert kicks == [True]
        assert work.take() == ([], 0)
