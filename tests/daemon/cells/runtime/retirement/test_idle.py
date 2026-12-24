"""Count all storage calls in a complete pass, including the ordinary Agent scan."""

from mobe.core.app.composition.cells.wiring import _RegistryHolder
from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.runtime.agents import register_agents
from mobe.identity import AgentRegistry, org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import org_fs, runtime
from tests.daemon.cells.runtime.holder.test_pass_cost import CountingStorage
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.orgfs.coordinator.support import OWNER


def test_finished_copies_need_no_idle_reads(tmp_path):
    storage, sid = org_fs(OWNER)
    fs = CountingStorage(storage)
    reg = AgentRegistry(tmp_path / "registry", owner="owner", machine="node")
    rt, log = runtime(
        tmp_path,
        fs,
        agent_holder=_RegistryHolder(reg),
        documents=CellDocuments(fs, OWNER),
    )
    try:
        spaces = [sid] + [
            fs.create_space(org_space_name(f"group-idle-{i}")).space_id
            for i in range(4)
        ]
        agents = [reg.create(f"worker-{i}") for i in range(50)]
        register_agents(rt, agents)
        rt.run_once()
        assert not rt.dirty() and fs.calls["write_text"] == 250
        original = read(fs, sid, agents[0])
        for agent in agents:
            assert reg.destroy(agent.actor, cleanup_reason="destroyed")
        fs.calls.clear()
        rt.run_once()
        assert fs.calls["write_text"] == 250 and len(reg.cell_cleanups()) == 50
        assert all(read(fs, s, a).retired for s in spaces for a in agents)
        fs.calls.clear()
        rt.run_once()
        assert 0 < fs.calls["listdir"] <= 12 * len(spaces)
        assert not fs.calls["write_text"] and not fs.calls["document_authors"]
        assert fs.calls["read_text_snapshot"] == fs.calls["read_text"] == 0
        agent = agents[1]
        node, version = rt._cache.copies(agent.cell_id)[sid]
        rt._cache.begin_withdrawal(
            agent.cell_id, sid, agent.agent_id, node, version, path(agent)
        )
        fs.calls.clear()
        rt.run_once()
        assert fs.calls["read_text_snapshot"] == 1 and not fs.calls["write_text"]
        assert not rt._cache.withdrawals()
        target = path(agents[0])
        fs.write_text(
            sid, target, encode(original), expect_version=fs.stat(sid, target).version
        )
        fs.calls.clear()
        rt.run_once()
        assert fs.calls["read_text_snapshot"] == fs.calls["write_text"] == 1
        assert read(fs, sid, agents[0]).retired
        assert "cell.pass_failed" not in log.names()
    finally:
        rt.close()
        reg.close()
        storage.close_effects(timeout=5.0)


def test_exclusion_changed_after_compaction(world):
    w = world
    assert w.reg.destroy(w.a.actor, cleanup_reason="destroyed")
    w.rt.run_once()
    assert read(w.fs, w.sid, w.a).retired
    w.rt._agents.publication.exclusions = lambda aid: (w.sid,)
    w.rt.run_once()
    missing(w.fs, w.sid, path(w.a))
