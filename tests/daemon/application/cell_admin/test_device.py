"""Agent cell updates must be complete before any registrar callback can run."""

from dataclasses import replace

import pytest

from mobe.core.app.application.actors.cell_admin import (
    check_agent_cell_update,
    get_agent_cell,
    update_agent_cell,
)
from mobe.core.app.application.model_binding.configure.cell import CellIntent
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.app.composition.cells.agents import AgentCellRegistrar
from mobe.core.domain.cells.model import thaw_json
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.acceptance.acceptance_support import boot_like_services
from tests.daemon.application.actors.main_agent.test_reset import call, reset
from tests.daemon.application.cell_admin.test_service import (
    CELL_ID,
    _make_app,
    _make_cell,
)
from tests.daemon.composition.cells.test_agent_cell_registration import (
    _Agents,
    _agent,
    _app,
)
from tests.daemon.user_agent.cell.test_cell_document import (
    ADAPTER_MEMBER,
    BOUND_PARAMS,
    USER_PARAMS,
    _user_app,
)
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def held_registrar(monkeypatch):
    """Replace both callbacks before attachment captures the bound methods."""
    changed = AgentCellRegistrar.cells_changed
    monkeypatch.setattr(AgentCellRegistrar, "cells_changed", lambda self, ids: 0)
    monkeypatch.setattr(
        AgentCellRegistrar, "reconcile_changed", lambda self, actors, changed: 0
    )
    return changed


@pytest.mark.parametrize(
    ("machine", "fields", "expected"),
    [
        ("current", {"params": {}}, {"agent.device": "current"}),
        (
            "current",
            {"params": {"responsibility": "notes"}},
            {"agent.device": "current", "responsibility": "notes"},
        ),
        (
            "current",
            {"params": {"agent.device": "current"}},
            {"agent.device": "current"},
        ),
        (None, {"params": {}}, {}),
        (None, {"params": {"agent.device": "other"}}, {"agent.device": "other"}),
        ("current", {"cellName": "renamed"}, {"agent.device": "old", "keep": True}),
    ],
    ids=[
        "empty",
        "omitted-key",
        "matching",
        "no-machine",
        "no-machine-explicit",
        "no-params",
    ],
)
def test_device_comes_from_registry_in_one_write(
    machine, fields, expected, held_registrar
):
    original = replace(_make_cell(), params={"agent.device": "old", "keep": True})
    app, _ = _make_app(cell=original)
    if machine:
        app.agents.get("worker").machine = machine
    request = {"name": "worker", "expectedRevision": original.revision, **fields}
    supplied = dict(fields.get("params", {}))
    runtime = app._cell_runtime
    check_agent_cell_update(app, request)
    assert runtime.update_calls == []
    result = update_agent_cell(app, request)
    assert fields.get("params", {}) == supplied
    assert len(runtime.update_calls) == 1
    assert runtime.update_calls[0]["params"] == (
        expected if "params" in fields else None
    )
    assert (
        runtime.lookup(CELL_ID).revision == result["revision"] == original.revision + 1
    )
    assert thaw_json(runtime.lookup(CELL_ID).params) == expected


@pytest.mark.parametrize("stored", ["old", None, ""])
def test_echoed_device_is_repaired_with_the_edit(stored, held_registrar):
    original = replace(
        _make_cell(), params={"agent.device": stored, "responsibility": "before"}
    )
    app, _ = _make_app(cell=original)
    app.agents.get("worker").machine = "current"
    shown = get_agent_cell(app, {"name": "worker"})["cell"]
    request = {
        "name": "worker",
        "expectedRevision": shown["revision"],
        "params": {**shown["params"], "responsibility": "after"},
    }
    runtime = app._cell_runtime
    check_agent_cell_update(app, request)
    assert runtime.update_calls == []
    assert runtime.lookup(CELL_ID) is original
    result = update_agent_cell(app, request)
    assert request["params"]["agent.device"] == stored
    assert len(runtime.update_calls) == 1
    saved = runtime.lookup(CELL_ID)
    assert saved.revision == result["revision"] == original.revision + 1
    assert thaw_json(saved.params) == {
        "agent.device": "current",
        "responsibility": "after",
    }


@pytest.mark.parametrize(
    "stored", [{}, {"agent.device": "old"}], ids=["absent", "outdated"]
)
@pytest.mark.parametrize("value", ["other", None, ""])
@pytest.mark.parametrize("operation", [check_agent_cell_update, update_agent_cell])
def test_device_override_writes_nothing(operation, value, stored, held_registrar):
    app, _ = _make_app(cell=replace(_make_cell(), params=stored))
    app.agents.get("worker").machine = "current"
    before = app._cell_runtime.lookup(CELL_ID)
    request = {
        "name": "worker",
        "cellName": "changed",
        "expectedRevision": before.revision,
        "params": {"agent.device": value},
    }
    with pytest.raises(DaemonRequestError, match=r"agent\.device") as caught:
        operation(app, request)
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert app._cell_runtime.update_calls == []
    assert app._cell_runtime.lookup(CELL_ID) is before


@pytest.mark.parametrize(
    ("stored", "echo"),
    [("current", False), ("old", False), (None, False), ("old", True)],
)
def test_user_adapter_edit_accepts_omitted_or_echoed_device(
    stored, echo, held_registrar
):
    params = dict(USER_PARAMS)
    if stored:
        params["agent.device"] = stored
    app = _user_app(params=params)
    agent = app.agents.get("mobe-user")
    agent.machine = "current"
    shown = get_agent_cell(app, {"name": agent.actor})["cell"]
    request = {
        "name": agent.actor,
        "expectedRevision": shown["revision"],
        "members": [ADAPTER_MEMBER],
        "params": {**shown["params"], **BOUND_PARAMS} if echo else dict(BOUND_PARAMS),
    }
    check_agent_cell_update(app, request)
    assert app._cell_runtime.update_calls == []
    assert update_agent_cell(app, request)["revision"] == 2
    assert len(app._cell_runtime.update_calls) == 1
    assert thaw_json(app._cell_runtime.lookup(agent.cell_id).params) == {
        **BOUND_PARAMS,
        "agent.device": agent.machine,
    }


def test_model_binding_repairs_echoed_device_in_one_write(held_registrar):
    base = _make_cell()
    original = replace(base, params={**thaw_json(base.params), "agent.device": "old"})
    app, _ = _make_app(cell=original)
    agent = app.agents.get("worker")
    agent.machine = "current"
    intent = CellIntent(app, agent, agent.uri)
    current, _ = intent.read()
    selection = {"kind": "codex", "model": "gpt-5"}
    intent.write(current, selection)
    saved, binding = intent.read()
    assert len(app._cell_runtime.update_calls) == 1
    assert saved.revision == original.revision + 1
    assert saved.param("agent.device") == agent.machine
    assert binding == selection


def test_reset_repairs_echoed_device_in_one_revision(golden_daemon, monkeypatch):
    daemon, _ = boot_like_services(
        golden_daemon(bound_owner=True, id_form=True), monkeypatch
    )
    app = daemon.app
    call(app, "agent.create", {"name": "worker"})
    agent = app.agents.require("worker")
    runtime = cell_runtime(app)
    before = runtime.update(
        agent.cell_id,
        params={
            "agent.device": "old",
            "responsibility": "notes",
            "cell.entry": agent.uri,
            "cell.members": {agent.uri: {"kind": "codex"}},
        },
    )
    runtime.run_once()
    assert runtime.lookup(agent.cell_id).param("agent.device") == "old" != agent.machine
    _, result = reset(app, agent.actor)
    assert result["reset"] is True
    after = runtime.lookup(agent.cell_id)
    assert after.revision == before.revision + 1
    assert thaw_json(after.params) == {
        "agent.device": agent.machine,
        "responsibility": "notes",
    }


@pytest.mark.parametrize("timing", ["held", "immediate", "late"])
def test_device_through_reset(held_registrar, golden_daemon, monkeypatch, timing):
    daemon, _ = boot_like_services(
        golden_daemon(bound_owner=True, id_form=True), monkeypatch
    )
    app = daemon.app
    call(app, "agent.create", {"name": "worker"})
    runtime = cell_runtime(app)
    registrar = app._agent_cell_registrar
    agent = app.agents.require("worker")
    assert registrar.settle(agent.actor)["state"] == "recorded"
    before = runtime.lookup(agent.cell_id)
    assert before.param("agent.device") == agent.machine
    call(
        app,
        "agent.cell.update",
        {
            "name": agent.actor,
            "expectedRevision": before.revision,
            "params": {
                "responsibility": "notes",
                "cell.entry": agent.uri,
                "cell.members": {agent.uri: {"kind": "claude"}},
            },
        },
    )
    updated = runtime.lookup(agent.cell_id)
    if timing == "immediate":
        assert held_registrar(registrar, [agent.cell_id]) == 1
    reset(app, agent.actor)
    cleared = runtime.lookup(agent.cell_id)
    if timing == "late":
        assert held_registrar(registrar, [agent.cell_id]) == 0
    final = runtime.lookup(agent.cell_id)
    assert updated.revision == before.revision + 1
    assert thaw_json(final.params) == {
        "agent.device": agent.machine,
        "responsibility": "notes",
    }
    assert (
        updated.param("agent.device") == cleared.param("agent.device") == agent.machine
    )


def test_restart_registration_repairs_a_persisted_missing_device(tmp_path):
    agent = _agent("worker")
    first = _app(tmp_path, _Agents(agent))
    try:
        runtime = cell_runtime(first)
        lost = runtime.update(agent.cell_id, params={"responsibility": "notes"})
        assert lost.param("agent.device") is None
    finally:
        close_cell_runtime(first)
    restarted = _app(tmp_path, _Agents(agent))
    try:
        current = cell_runtime(restarted).lookup(agent.cell_id)
        assert current.revision == lost.revision + 1
        assert thaw_json(current.params) == {
            "responsibility": "notes",
            "agent.device": agent.machine,
        }
    finally:
        close_cell_runtime(restarted)
