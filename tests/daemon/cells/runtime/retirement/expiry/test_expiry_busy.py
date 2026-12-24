"""The last two steps of an expiry never wait for the registry and lose to a registration.

Another thread holds the registry lock exactly while the pass asks, or another
connection holds the write lock of the registry database for a whole pass. The races
register the Agent again on a second thread while the cell pass finishes it.
"""

import time

import pytest

from mobe.core.domain.cells.runtime.agents import register_agents
from tests.daemon.cells.runtime.retirement.expiry.test_expiry import (
    DAY,
    T0,
    gone,
    passes,
    retire,
)
from tests.daemon.cells.runtime.retirement.expiry.test_expiry import clock as clock
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.identity.agents.registry.cleanup.test_forget_busy import (
    PROMPT,
    lock_held,
    race,
    write_held,
)

HOUR = 3_600_000
AGENTS = 8


def withdrawn(w, clock):
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    w.rt.run_once()
    missing(w.fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(w.a.cell_id) == retired
    return record, retired


def test_busy_registry_at_the_last_check_keeps_cell_and_record(
    world, clock, monkeypatch
):
    w = world
    cid = w.a.cell_id
    record, retired = withdrawn(w, clock)
    holder = w.rt._agents.registry
    current = holder.cleanup_current
    asked = []

    def while_busy(found, **how):
        if how.get("wait", True):
            return current(found, **how)
        assert w.rt._lock._is_owned()
        with lock_held(w.reg):
            started = time.monotonic()
            answer = current(found, **how)
            asked.append((answer, time.monotonic() - started < PROMPT))
        return answer

    with monkeypatch.context() as m:
        m.setattr(holder, "cleanup_current", while_busy)
        w.rt.run_once()
    assert asked == [(None, True)]
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == retired
    assert cid in w.rt._cache.load() and w.log.names() == []
    w.rt.run_once()
    gone(w.reg, w.rt, cid)
    assert w.log.names() == []


def test_busy_registry_at_the_deletion_keeps_the_record(world, clock, monkeypatch):
    w = world
    cid = w.a.cell_id
    record, retired = withdrawn(w, clock)
    holder = w.rt._agents.registry
    forget = holder.forget_cleanup
    asked = []

    def while_busy(found):
        assert not w.rt._lock._is_owned()
        with lock_held(w.reg):
            started = time.monotonic()
            answer = forget(found)
            asked.append((answer, time.monotonic() - started < PROMPT))
        return answer

    with monkeypatch.context() as m:
        m.setattr(holder, "forget_cleanup", while_busy)
        w.rt.run_once()
    assert asked == [(False, True)]
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) is None
    assert cid not in w.rt._cache.load() and w.log.names() == []
    w.rt.run_once()
    gone(w.reg, w.rt, cid)
    assert w.log.names() == []


def test_write_of_another_process_keeps_the_record_for_the_next_pass(world, clock):
    w = world
    cid = w.a.cell_id
    record, retired = withdrawn(w, clock)
    with write_held(w.reg):
        started = time.monotonic()
        w.rt.run_once()
        assert time.monotonic() - started < PROMPT
        assert w.rt.lookup(cid) is None and cid not in w.rt._cache.load()
        w.rt.run_once()
    assert w.reg.cell_cleanups() == (record,) and w.log.names() == []
    w.rt.run_once()
    gone(w.reg, w.rt, cid)
    assert w.log.names() == []


@pytest.mark.parametrize("first", ["register", "forget", "together"])
def test_registration_against_the_finishing_pass_keeps_agent_and_cell(
    world, clock, first
):
    w = world
    agents = [w.a]
    for number in range(1, AGENTS):
        agents.append(w.reg.create(f"worker{number}"))
        w.publish(agents[-1])
    for number, agent in enumerate(agents):
        clock[0] = T0 + number * HOUR
        assert w.reg.destroy(agent.actor, cleanup_reason="destroyed")
    w.rt.run_once()
    back = []
    for number, agent in enumerate(agents):
        cid = agent.cell_id
        clock[0] = T0 + number * HOUR + 30 * DAY
        w.rt.run_once()
        missing(w.fs, w.sid, path(agent))
        assert w.rt.lookup(cid).retired
        assert len(w.reg.cell_cleanups()) == AGENTS - number

        def register(agent=agent, number=number):
            time.sleep(number * 0.002 if first == "together" else 0)
            same = w.reg.create(agent.actor, entity_token=agent.entity_token)
            register_agents(w.rt, [same])
            return same

        same = race(first, register, w.rt.run_once)["register"]
        back.append(same)
        assert same.agent_id == agent.agent_id
        assert len(w.reg.cell_cleanups()) == AGENTS - number - 1
        passes(w.rt)
        w.sync()
        for earlier in back:
            doc = read(w.member, w.sid, earlier)
            assert not doc.retired and doc.name == earlier.actor
            assert w.rt.lookup(earlier.cell_id) == doc
            assert w.reg.get_by_agent_id(earlier.agent_id) == earlier
    assert w.reg.cell_cleanups() == () and len(w.reg.list()) == AGENTS
    assert "cell.pass_failed" not in w.log.names()
