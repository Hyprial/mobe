"""The landing file blocks exchange while local registration remains available."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
    TRANSFER_EXCLUSIONS_RELPATH,
    OrgAgentExclusionStore,
)
from mobe.core.domain.cells.runtime import CellRuntime
from mobe.core.engine.transfer.landing.registry import _adopt_carried_org_exclusions
from tests.daemon.cells.runtime.cell_runtime_support import Log
from tests.daemon.cells.runtime.holder.test_rows import PowerLoss
from tests.daemon.composition.cells.test_cell_runtime_wiring import (
    _agent,
    _Agents,
    _app,
)

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="POSIX modes and symlinks; Windows uses ACLs"
)


@pytest.fixture
def landing(tmp_path, monkeypatch):
    app = _app(tmp_path)
    app.mobe_home.mkdir(mode=0o700)
    agent = _agent("worker")
    app.agents = _Agents(agent)
    home = app.mobe_home / "agents" / agent.actor
    home.mkdir(mode=0o700, parents=True)
    file = home / TRANSFER_EXCLUSIONS_RELPATH
    file.parent.mkdir(mode=0o700)
    sid = app.fs.spaces()[0].space_id
    writes = []
    write = app.fs.write_text

    def record(space, node, content, **kwargs):
        writes.append((space, content))
        return write(space, node, content, **kwargs)

    def adopt():
        _adopt_carried_org_exclusions(
            dest=home,
            machine_home=app.mobe_home,
            registry=SimpleNamespace(require=lambda _: agent),
            actor=agent.actor,
        )

    monkeypatch.setattr(app.fs, "write_text", record)
    monkeypatch.setattr(CellRuntime, "start", lambda self: None)
    try:
        yield app, agent, file, sid, writes, adopt
    finally:
        close_cell_runtime(app)


@pytest.mark.parametrize("payload", ["[]", "broken", "link"])
def test_carried_file_permits_registration_and_defers_cached_flush(landing, payload):
    app, agent, file, sid, writes, _ = landing
    if payload == "link":
        file.symlink_to(file.with_name("absent"))
    else:
        file.write_text(payload)
        file.chmod(0o600)
    rt = cell_runtime(app)
    assert rt.lookup(agent.cell_id) is not None
    assert app._agent_cell_registrar.settle(agent.actor)["state"] == "recorded"
    file.unlink()
    app._agent_cell_registrar.settle(agent.actor)
    assert agent.cell_id in rt.dirty()
    close_cell_runtime(app)
    app._cell_runtime_closed = False
    file.write_text("[]")
    file.chmod(0o600)
    rt = cell_runtime(app)
    rt.run_once()
    assert not writes and agent.cell_id in rt.dirty()
    file.unlink()
    rt.run_once()
    assert writes and not rt.dirty()


@pytest.mark.parametrize(
    "stop", ["registered", "adopted", "unlinked", "put", "mark_clean"]
)
def test_landing_restart_after_each_commit(landing, monkeypatch, stop):
    app, agent, file, sid, writes, adopt = landing
    file.write_text(json.dumps([{"agentId": agent.agent_id, "directorySpace": sid}]))
    file.chmod(0o600)
    if stop == "put":
        from mobe.core.domain.cells.runtime import CellCache

        put = CellCache.put

        def crash_put(*args, **kwargs):
            put(*args, **kwargs)
            raise PowerLoss

        with monkeypatch.context() as patch:
            patch.setattr(CellCache, "put", crash_put)
            with pytest.raises(PowerLoss):
                cell_runtime(app)
        assert app._cell_runtime._cache.load()[agent.cell_id][1]
        close_cell_runtime(app)
        app._cell_runtime_closed = False
    rt = cell_runtime(app)
    rt.run_once()
    assert rt.lookup(agent.cell_id) is not None and not writes
    if stop not in ("registered", "put"):
        owner, name = {
            "adopted": (OrgAgentExclusionStore, "adopt_for_agent"),
            "unlinked": (Path, "unlink"),
            "mark_clean": (rt._cache, "mark_clean"),
        }[stop]
        original = getattr(owner, name)

        def crash(*args, **kwargs):
            value = original(*args, **kwargs)
            if name != "unlink" or args[0] == file:
                raise PowerLoss
            return value

        with monkeypatch.context() as patch:
            patch.setattr(owner, name, crash)
            with pytest.raises(PowerLoss):
                adopt()
                app._agent_cell_registrar.settle(agent.actor)
                rt.run_once()
    close_cell_runtime(app)
    app._cell_runtime_closed = False
    rt = cell_runtime(app)
    rt.run_once()
    if file.exists():
        assert rt.lookup(agent.cell_id) is not None
        adopt()
    app._agent_cell_registrar.settle(agent.actor)
    rt.run_once()
    assert rt.lookup(agent.cell_id) and not file.exists() and not rt.dirty()
    assert OrgAgentExclusionStore(app.mobe_home).is_excluded(agent.agent_id, sid)
    assert not writes


def test_unsafe_carried_parent_blocks_only_exchange(landing):
    app, agent, file, sid, writes, _ = landing
    file.parent.rmdir()
    file.parent.symlink_to(file.parent.with_name("missing"), target_is_directory=True)
    rt = cell_runtime(app)
    rt.run_once()
    assert rt.lookup(agent.cell_id) is not None and not writes
    file.parent.unlink()
    app._agent_cell_registrar.settle(agent.actor)
    rt.run_once()
    assert rt.lookup(agent.cell_id) is not None and writes


@pytest.mark.parametrize("carried", [False, True])
def test_local_cell_usable_while_runtime_reports_redacted_warnings(landing, carried):
    app, agent, file, sid, writes, _ = landing
    app._log = log = Log()
    if carried:
        file.write_text("private-payload")
    else:
        state = app.mobe_home / "state"
        state.mkdir()
        state.chmod(0o755)
    rt = cell_runtime(app)
    registrar = app._agent_cell_registrar
    for _ in range(3):
        assert registrar.settle(agent.actor)["state"] == "recorded"
        rt.run_once()
    assert not writes and rt.lookup(agent.cell_id) is not None
    edit = rt.update(agent.cell_id, name="local edit")
    rt.run_once()
    assert rt.lookup(agent.cell_id) == edit and not writes
    assert "cell.agent_registration_failed" not in log.names()
    if carried:
        file.unlink()
    else:
        assert state.stat().st_mode & 0o777 == 0o755
        state.rmdir()
    assert registrar.settle(agent.actor)["state"] == "recorded"
    rt.run_once()
    assert writes
    if carried:
        file.write_text("private-payload")
    else:
        state.mkdir()
        state.chmod(0o755)
    for _ in range(3):
        registrar.settle(agent.actor)
        rt.run_once()
    events = [
        (level, name, fields)
        for level, name, fields in log.events
        if name.startswith(("cell.agent_exclusions_", "cell.agent_landing_"))
    ]
    assert str(app.mobe_home) not in str(events) and "private-payload" not in str(
        events
    )
    if carried:
        assert (
            events
            == [
                (
                    "warn",
                    "cell.agent_landing_pending",
                    {"cell": agent.cell_id, "reason": "carried-exclusions"},
                )
            ]
            * 2
        )
    else:
        assert [e[1] for e in events] == [
            "cell.agent_exclusions_failed",
            "cell.agent_exclusions_recovered",
            "cell.agent_exclusions_failed",
        ]
        assert state.stat().st_mode & 0o777 == 0o755
