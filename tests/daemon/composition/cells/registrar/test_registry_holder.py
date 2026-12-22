"""Registry snapshots, live reads and the first pass over a reopened Agent directory."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.app.composition.cells.wiring import _RegistryHolder
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.runtime import CellRuntime
from tests.daemon.cells.runtime.holder.test_rows import AID, CID, SPEC, unavailable
from tests.daemon.cells.runtime.holder.test_rows import world as world
from tests.daemon.composition.cells.test_cell_runtime_wiring import _app

from .test_lookup_by_id import _opened


def test_first_pass_sees_persisted_registry_before_registration(tmp_path, monkeypatch):
    with _opened(tmp_path) as first:
        aid = first.agents.create("worker").agent_id
    with _opened(tmp_path, machine="renamed") as reopened:
        app = _app(tmp_path)
        app.agents = reopened.agents
        seen = []
        begin = _RegistryHolder.begin_pass

        def observe(holder):
            begin(holder)
            seen.append((holder(aid), holder.live(aid)))

        monkeypatch.setattr(_RegistryHolder, "begin_pass", observe)
        monkeypatch.setattr(CellRuntime, "start", CellRuntime.run_once)
        try:
            assert cell_runtime(app) is not None
            assert seen[0] == (True, True)
        finally:
            close_cell_runtime(app)


def test_registry_snapshot_and_live_lookup_are_independent():
    records = {AID: SimpleNamespace(agent_id=AID)}
    registry = SimpleNamespace(list=lambda: records.values(), by_agent_id=records.get)
    holder = _RegistryHolder(registry)
    holder.begin_pass()
    records.clear()
    assert holder(AID) is True and holder.live(AID) is False
    holder.begin_pass()
    records[AID] = SimpleNamespace(agent_id=AID)
    assert holder(AID) is False and holder.live(AID) is True
    registry.list = unavailable
    holder.begin_pass()
    assert holder(AID) is None and holder.live(AID) is True
    registry.by_agent_id = unavailable
    with pytest.raises(OSError):
        holder.live(AID)


def test_missing_registry_refuses_writes(world):
    rt = world.start(holder=_RegistryHolder(None))
    rt.run_once()
    with pytest.raises(CellError, match="registry-unavailable"):
        rt.ensure(SPEC)


@pytest.mark.parametrize("retired", [False, True])
def test_mid_pass_ensure_preserves_new_holder(world, monkeypatch, retired):
    w = world
    c = w.seed(w.start("peer"))
    w.put(replace(c, name="remote", retired=retired, revision=4))
    records = {}
    registry = SimpleNamespace(list=lambda: records.values(), by_agent_id=records.get)
    rt = w.start(holder=_RegistryHolder(registry))
    read = w.fs.read_text_snapshot
    created = []

    def register(*args, **kwargs):
        snapshot = read(*args, **kwargs)
        if not created:
            records[AID] = SimpleNamespace(agent_id=AID)
            created.append(rt.ensure(SPEC))
        return snapshot

    monkeypatch.setattr(w.fs, "read_text_snapshot", register)
    rt.run_once()
    assert created and rt.lookup(CID) == w.read() == replace(created[0], revision=5)


def test_negative_snapshot_rechecked_under_lock_even_after_a_miss(world):
    w = world
    w.seed(w.start("peer"))
    calls = []

    def lookup(aid):
        calls.append((aid, rt._lock._is_owned()))
        if len(calls) == 1:
            return None
        raise OSError("registry unavailable")

    registry = SimpleNamespace(list=lambda: (), by_agent_id=lookup)
    rt = w.start(holder=_RegistryHolder(registry))
    rt._agents.begin()
    cell = w.read()
    assert rt._agents.held(cell) is False
    assert rt._agents.held(cell) is None
    assert calls == [(AID, True), (AID, True)]
    rt.run_once()
    assert rt.lookup(CID) is None and not w.cache.copies(CID)
