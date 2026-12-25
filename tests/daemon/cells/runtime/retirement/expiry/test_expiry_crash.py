"""Stop at each step of an expiry and reopen the home. Register again between the steps."""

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


class Crash(BaseException):
    pass


CUTS = [
    ("cache", "begin_withdrawal", "after", "cell record pending document"),
    ("fs", "write_text", "after", "cell record pending"),
    ("cache", "advance_withdrawal", "before", "cell record pending"),
    ("fs", "remove", "before", "cell record pending"),
    ("fs", "remove", "after", "cell record pending"),
    ("cache", "drop_copy", "before", "cell record pending"),
    ("cache", "clear_withdrawal", "before", "cell record pending"),
    ("cache", "drop_cell", "before", "cell record"),
    ("cache", "drop_cell", "after", "record"),
    ("registry", "forget_cleanup", "before", "record"),
    ("registry", "forget_cleanup", "after", ""),
]


@pytest.mark.parametrize(
    ("where", "method", "side", "left"), CUTS, ids=["-".join(c[:3]) for c in CUTS]
)
def test_crash_then_reopen_finishes(
    world, clock, monkeypatch, where, method, side, left
):
    w = world
    cid = w.a.cell_id
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    target = {"cache": w.rt._cache, "fs": w.fs, "registry": w.rt._agents.registry}[
        where
    ]
    call = getattr(target, method)

    def interrupt(*args, **kwargs):
        if side == "after":
            call(*args, **kwargs)
        raise Crash

    with monkeypatch.context() as m:
        m.setattr(target, method, interrupt)
        with pytest.raises(Crash):
            passes(w.rt, 4)
    w.rt.close()
    w.reg.close()
    reg = w.registry()
    reg._clock = lambda: clock[0]
    rt, log = w.start(reg)
    state = []
    if rt.lookup(cid) is not None:
        assert rt.lookup(cid) == retired
        state.append("cell")
    if reg.cell_cleanups():
        assert reg.cell_cleanups() == (record,)
        state.append("record")
    if rt._cache.withdrawals():
        state.append("pending")
    if (
        any(
            row.path == path(w.a) and not row.deleted
            for row in w.fs.listdir(w.sid, "id:root", recursive=True)
        )
        and w.fs.read_text(w.sid, path(w.a))[0] != "{}"
    ):
        state.append("document")
    assert " ".join(state) == left
    passes(rt)
    w.sync()
    for fs in (w.fs, w.member, w.peer):
        missing(fs, w.sid, path(w.a))
    gone(reg, rt, cid)
    assert "cell.pass_failed" not in log.names()


def again(w):
    same = w.reg.create("worker", entity_token=w.a.entity_token)
    assert not w.reg.cell_cleanups()
    return same


def live_again(w, same, minimum):
    register_agents(w.rt, [same])
    passes(w.rt)
    w.sync()
    doc = read(w.member, w.sid, same)
    assert not doc.retired and doc.revision >= minimum
    assert w.rt.lookup(same.cell_id) == doc and not w.reg.cell_cleanups()
    assert "cell.pass_failed" not in w.log.names()


def test_registered_again_after_the_withdrawal(world, clock):
    w = world
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    w.rt.run_once()
    missing(w.fs, w.sid, path(w.a))
    same = again(w)
    passes(w.rt)
    assert w.rt.lookup(w.a.cell_id) == retired
    live_again(w, same, retired.revision + 1)


def test_registered_again_inside_the_deletion_of_the_cell(world, clock, monkeypatch):
    w = world
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    w.rt.run_once()
    holder = w.rt._agents.registry
    current = holder.cleanup_current
    arrived = []

    def register_first(found, **how):
        if w.rt._lock._is_owned() and not arrived:
            arrived.append(again(w))
        return current(found, **how)

    monkeypatch.setattr(holder, "cleanup_current", register_first)
    w.rt.run_once()
    assert arrived and w.rt.lookup(w.a.cell_id) == retired
    assert w.a.cell_id in w.rt._cache.load()
    live_again(w, arrived[0], retired.revision + 1)
    assert w.log.names().count("cell.cleanup_deferred") <= 1


def test_registered_again_between_the_cell_and_the_record(world, clock, monkeypatch):
    w = world
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    w.rt.run_once()
    holder = w.rt._agents.registry
    forget = holder.forget_cleanup
    arrived = []

    def register_first(found):
        arrived.append(again(w))
        assert w.rt.lookup(w.a.cell_id) is None
        return forget(found)

    monkeypatch.setattr(holder, "forget_cleanup", register_first)
    w.rt.run_once()
    assert (
        len(arrived) == 1 and w.reg.require("worker").entity_token == w.a.entity_token
    )
    monkeypatch.undo()
    live_again(w, arrived[0], 1)
