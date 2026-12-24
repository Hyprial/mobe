"""The inverse of a lifecycle remove restores the exact incarnation, also after publication."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.agents import AgentCellRegistrar
from mobe.identity import CreateAgentCommand, DestroyAgentCommand
from mobe.kernel import LifecycleMutationRequest
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world


@pytest.mark.parametrize("reason", [None, "moved", "destroyed"])
@pytest.mark.parametrize("published", [False, True])
def test_compensation_restores_the_same_agent(world, reason, published):
    w = world
    reg, agent = w.reg, w.a
    revision = [1]
    directory = SimpleNamespace(
        list=reg.list, get=reg.get, agent_set_revision=lambda: revision[0]
    )
    registrar = AgentCellRegistrar(w.rt, directory, None)
    try:
        registrar.reconcile()
        w.rt.run_once()
        w.sync()
        before = read(w.member, w.sid, agent)
        version = w.fs.stat(w.sid, path(agent)).version
        command = DestroyAgentCommand("remove", agent.actor, cleanup_reason=reason)
        receipt = reg.apply_lifecycle(
            LifecycleMutationRequest("remove", "op:forward:4", "op", None, command)
        )[0]
        revision[0] += 1
        registrar.reconcile_changed((agent.actor,), True)
        assert reg.cell_cleanups()
        if published:
            w.rt.run_once()
            w.sync()
            if reason == "destroyed":
                retirement = read(w.member, w.sid, agent)
                assert retirement.retired and retirement.revision > before.revision
                before = replace(before, revision=retirement.revision + 1)
            else:
                missing(w.member, w.sid, path(agent))
        restore = LifecycleMutationRequest(
            "restore",
            "op:compensation:4",
            "op",
            receipt.resource_token,
            CreateAgentCommand("restore", agent.actor),
        )
        assert reg.apply_lifecycle(restore)[0].changed
        restored = reg.require(agent.actor)
        assert restored.entity_token == agent.entity_token
        assert restored.agent_id == agent.agent_id
        assert reg.cell_cleanups() == ()
        revision[0] += 1
        registrar.reconcile_changed((agent.actor,), True)
        for _ in range(3):
            w.rt.run_once()
        w.sync()
        after = read(w.member, w.sid, agent)
        assert not after.retired
        assert (after.revision, after.name, after.members, after.params) == (
            before.revision,
            before.name,
            before.members,
            before.params,
        )
        if not published:
            assert after == before
            assert w.fs.stat(w.sid, path(agent)).version == version
        assert agent.cell_id not in w.rt.dirty()
        assert not w.rt._cache.withdrawals()
        assert w.log.names() == []
    finally:
        registrar.detach()
