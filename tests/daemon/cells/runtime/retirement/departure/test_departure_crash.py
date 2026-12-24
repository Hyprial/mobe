"""Stop a leave at each step of one withdrawal, reopen the home and enter the leave again.

The mark is memory only, so the reopened runtime publishes again when a pass runs
before the leave is resumed. Both orders end with no document of this device.
"""

import pytest

from mobe.core.domain.cells.runtime import leave_agent_space
from tests.daemon.cells.runtime.retirement.departure.test_departure import (
    crew,
    incomplete,
    passes,
    present,
    published,
)
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path
from tests.daemon.cells.runtime.retirement.test_retirement import world as world


class Crash(BaseException):
    pass


CUTS = [
    ("cache", "begin_withdrawal", "before"),
    ("cache", "begin_withdrawal", "after"),
    ("fs", "write_text", "after"),
    ("cache", "advance_withdrawal", "before"),
    ("fs", "remove", "before"),
    ("fs", "remove", "after"),
    ("cache", "drop_copy", "before"),
    ("cache", "clear_withdrawal", "before"),
]
IDS = ["-".join(cut) for cut in CUTS]


def crash_and_reopen(w, monkeypatch, where, method, side):
    target = {"cache": w.rt._cache, "fs": w.fs}[where]
    call = getattr(target, method)

    def interrupt(*args, **kwargs):
        if side == "after":
            call(*args, **kwargs)
        raise Crash

    with monkeypatch.context() as m:
        m.setattr(target, method, interrupt)
        with pytest.raises(Crash):
            leave_agent_space(w.rt, w.sid)
    assert not w.rt._pass_lock.locked() and not w.rt._lock._is_owned()
    w.sync()
    w.rt.close()
    w.reg.close()
    reg = w.registry()
    rt, log = w.start(reg)
    assert rt._agents.leaving == set()
    return reg, rt, log


def nothing_left(w, rt, log, agents):
    w.sync()
    for agent in agents:
        for fs in (w.fs, w.peer, w.member):
            missing(fs, w.sid, path(agent))
        assert w.sid not in rt._cache.copies(agent.cell_id)
    assert not rt._cache.withdrawals()
    assert incomplete(log) == [] and "cell.pass_failed" not in log.names()


@pytest.mark.parametrize(("where", "method", "side"), CUTS, ids=IDS)
def test_the_leave_entered_again_at_once_finishes(
    world, monkeypatch, where, method, side
):
    w = world
    mine = crew(w, "second-worker")
    reg, rt, log = crash_and_reopen(w, monkeypatch, where, method, side)
    leave_agent_space(rt, w.sid)
    nothing_left(w, rt, log, mine)
    assert {agent.actor for agent in reg.list()} == {"worker", "second-worker"}
    assert rt._agents.leaving == {w.sid}


@pytest.mark.parametrize(("where", "method", "side"), CUTS, ids=IDS)
def test_passes_before_the_resume_publish_and_the_leave_withdraws_again(
    world, monkeypatch, where, method, side
):
    w = world
    mine = crew(w, "second-worker")
    reg, rt, log = crash_and_reopen(w, monkeypatch, where, method, side)
    passes(rt, 6)
    w.sync()
    for agent in mine:
        published(w, agent, rt=rt)
    assert not rt._cache.withdrawals() and "cell.pass_failed" not in log.names()
    leave_agent_space(rt, w.sid)
    nothing_left(w, rt, log, mine)
    passes(rt)
    nothing_left(w, rt, log, mine)


@pytest.mark.parametrize(("where", "method", "side"), CUTS, ids=IDS)
def test_a_destroyed_agent_keeps_its_record_through_the_crash(
    world, monkeypatch, where, method, side
):
    w = world
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    reg, rt, log = crash_and_reopen(w, monkeypatch, where, method, side)
    assert reg.cell_cleanups() == (record,)
    passes(rt)
    assert not rt._cache.withdrawals() and "cell.pass_failed" not in log.names()
    leave_agent_space(rt, w.sid)
    nothing_left(w, rt, log, [w.a])
    assert reg.cell_cleanups() == (record,)
    passes(rt)
    nothing_left(w, rt, log, [w.a])
    assert reg.cell_cleanups() == (record,)


def test_before_the_first_pass_a_record_is_kept_and_the_event_says_so(world):
    """No pass saw the record before the restart: the document is the living one."""
    w = world
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    w.rt.close()
    w.reg.close()
    reg = w.registry()
    rt, log = w.start(reg)
    leave_agent_space(rt, w.sid)
    unknown = {
        "space": w.sid,
        "reason": "membership-unknown",
        "withdrawn": 0,
        "kept": 1,
    }
    assert present(w.fs, w.sid, path(w.a)) and not rt._cache.withdrawals()
    assert reg.cell_cleanups() == (record,) and incomplete(log) == [unknown]
    leave_agent_space(rt, w.sid, finished=True)
    passes(rt)
    leave_agent_space(rt, w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert w.sid not in rt._cache.copies(w.a.cell_id)
    assert not rt._cache.withdrawals() and incomplete(log) == [unknown]
    assert reg.cell_cleanups() == (record,) and "cell.pass_failed" not in log.names()


@pytest.mark.parametrize("method", ["drop_copy", "clear_withdrawal"])
def test_a_stop_inside_the_last_step_keeps_the_journal_row(world, monkeypatch, method):
    """The remembered copy goes first, so the row that stays lets the next leave finish."""
    w = world
    cid = w.a.cell_id

    def interrupt(*args, **kwargs):
        raise Crash

    with monkeypatch.context() as m:
        m.setattr(w.rt._cache, method, interrupt)
        with pytest.raises(Crash):
            leave_agent_space(w.rt, w.sid)
    assert not w.rt._pass_lock.locked() and not w.rt._lock._is_owned()
    w.sync()
    missing(w.fs, w.sid, path(w.a))
    assert [(c, s) for c, s, *_ in w.rt._cache.withdrawals()] == [(cid, w.sid)]
    assert (w.sid in w.rt._cache.copies(cid)) is (method == "drop_copy")

    leave_agent_space(w.rt, w.sid)
    nothing_left(w, w.rt, w.log, [w.a])
