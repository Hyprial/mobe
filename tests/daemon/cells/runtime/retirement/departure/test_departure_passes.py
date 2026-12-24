"""A leave against the cell thread: a pass that is writing, its hooks, and later passes.

The pass and the leave run on two threads here, as in the daemon. A pass is stopped at
a chosen call, the leave is started and has marked the space before the pass goes on.

No bound here is an upper limit on real time. A leave that waits for a pass gets a
limit far above anything a test takes, so only the order of events decides. The waits
with ``WAIT_S`` guard against a hang; they measure nothing.
"""

import sqlite3
import threading
import time

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import CellScope
from mobe.core.domain.cells.runtime import leave_agent_space
from mobe.core.domain.cells.runtime import retirement as retirement_module
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.retirement.departure.test_departure import (
    INCOMPLETE,
    crew,
    incomplete,
    passes,
    present,
    published,
    warnings,
)
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.orgfs.coordinator.support import OWNER

WAIT_S = 60.0
PATIENT_MS = 600_000


class Leave:
    """The leaving thread. ``start`` returns once the space is marked."""

    def __init__(self, w, monkeypatch):
        self.w = w
        self.errors = []
        self.thread = None
        monkeypatch.setattr(retirement_module, "LEAVE_WITHDRAWAL_LIMIT_MS", PATIENT_MS)

    def _run(self):
        try:
            leave_agent_space(self.w.rt, self.w.sid)
        except BaseException as error:
            self.errors.append(error)

    def start(self):
        assert self.thread is None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + WAIT_S
        while self.w.sid not in self.w.rt._agents.leaving:
            assert time.monotonic() < deadline and not self.errors
            time.sleep(0.001)

    def done(self):
        assert self.thread is not None
        self.thread.join(WAIT_S)
        assert not self.thread.is_alive() and self.errors == []


def test_a_pass_past_its_checks_stops_at_the_last_one(world, monkeypatch):
    w = world
    cid = w.a.cell_id
    copies = w.rt._agents
    w.rt.update(cid, name="renamed")
    flush, stat, write = copies.flush, w.rt._mirror.stat, w.fs.write_text
    leave = Leave(w, monkeypatch)
    inside, chosen, texts = [], [], []

    def in_flush(space, cell, writer_of):
        inside.append(cell.cell_id)
        try:
            return flush(space, cell, writer_of)
        finally:
            inside.pop()

    def leave_after_the_checks(space, kind, cell_id):
        found = stat(space, kind, cell_id)
        if inside and leave.thread is None:
            chosen.extend(s.space_id for s in copies._targets[CellScope.of_org()])
            assert not copies.unavailable(cid, w.sid)
            leave.start()
            assert w.rt._pass_lock.locked() and leave.thread.is_alive()
        return found

    def record(sid, ref, text, **options):
        texts.append(text)
        return write(sid, ref, text, **options)

    monkeypatch.setattr(copies, "flush", in_flush)
    monkeypatch.setattr(w.rt._mirror, "stat", leave_after_the_checks)
    monkeypatch.setattr(w.fs, "write_text", record)
    w.rt.run_once()
    leave.done()
    w.sync()

    assert chosen == [w.sid]
    assert texts == ["{}"]
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert cid in w.rt.dirty() and w.rt.lookup(cid).name == "renamed"
    assert not copies.wait.active((cid, w.sid))
    assert (w.sid, cid) not in w.rt._blocked and (cid, w.sid) not in copies.deferred
    assert not w.rt._cache.withdrawals() and w.sid not in w.rt._cache.copies(cid)
    assert warnings(w.log) == [] and incomplete(w.log) == []


def test_a_write_already_sent_is_finished_and_then_withdrawn(world, monkeypatch):
    w = world
    cid = w.a.cell_id
    w.rt.update(cid, name="renamed")
    write = w.fs.write_text
    leave = Leave(w, monkeypatch)
    texts = []

    def leave_before_it_lands(sid, ref, text, **options):
        if leave.thread is None:
            leave.start()
        texts.append(text)
        return write(sid, ref, text, **options)

    monkeypatch.setattr(w.fs, "write_text", leave_before_it_lands)
    w.rt.run_once()
    leave.done()
    w.sync()

    assert len(texts) == 2 and decode(texts[0]).name == "renamed" and texts[1] == "{}"
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert not w.rt._cache.withdrawals() and w.sid not in w.rt._cache.copies(cid)
    assert (cid, w.sid) not in w.rt._agents.written
    assert warnings(w.log) == [] and incomplete(w.log) == []
    passes(w.rt)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    assert warnings(w.log) == []


def test_a_retirement_in_flight_stops_without_a_warning(world, monkeypatch):
    w = world
    before = read(w.fs, w.sid, w.a)
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    documents = w.rt._mirror.agent_documents
    leave = Leave(w, monkeypatch)

    def leave_after_the_read(space, cell_ids, writer_of, **options):
        results = documents(space, cell_ids, writer_of, **options)
        if leave.thread is None:
            leave.start()
        return results

    monkeypatch.setattr(w.rt._mirror, "agent_documents", leave_after_the_read)
    w.rt.run_once()
    leave.done()
    w.sync()

    assert before.members and not before.retired
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,)
    assert "cell.cleanup_deferred" not in w.log.names()
    assert warnings(w.log) == [] and not w.rt._cache.withdrawals()
    monkeypatch.undo()
    passes(w.rt)
    assert warnings(w.log) == [] and w.reg.cell_cleanups() == (record,)


def test_an_old_document_kept_because_of_the_leave_is_no_warning(world, monkeypatch):
    w = world
    old = cell_path("agent", w.a.cell_id)
    write_as_older_release(w.fs, w.sid, old, encode(read(w.fs, w.sid, w.a)), OWNER)
    documents = w.rt._documents
    monkeypatch.setattr(documents, "_due", lambda key: True)
    drop = documents.drop_old
    seen = []

    def marked_meanwhile(sid, cell_id, node_id, version, confirm=None):
        with w.rt._lock:
            w.rt._agents.leaving.add(sid)
        seen.append(drop(sid, cell_id, node_id, version, confirm))
        return seen[-1]

    monkeypatch.setattr(documents, "drop_old", marked_meanwhile)
    passes(w.rt, 2)
    assert seen == [False] and present(w.fs, w.sid, old)
    assert "cell.old_document_kept" not in w.log.names() and warnings(w.log) == []
    monkeypatch.undo()
    leave_agent_space(w.rt, w.sid)
    missing(w.fs, w.sid, old)
    missing(w.fs, w.sid, path(w.a))


def test_a_hook_that_waits_for_the_leave_costs_the_limit_and_no_more(
    world, monkeypatch
):
    w = world
    limit_ms = 300
    monkeypatch.setattr(retirement_module, "LEAVE_WITHDRAWAL_LIMIT_MS", limit_ms)
    entered, left = threading.Event(), threading.Event()

    def wait_for_the_leave(_generation):
        entered.set()
        assert left.wait(WAIT_S)

    w.rt.on_index(wait_for_the_leave)
    w.rt.update(w.a.cell_id, name="renamed")
    running = threading.Thread(target=w.rt.run_once, daemon=True)
    running.start()
    assert entered.wait(WAIT_S) and w.rt._pass_lock.locked()

    started = time.monotonic()
    leave_agent_space(w.rt, w.sid)
    waited = time.monotonic() - started
    still_in_its_hook = running.is_alive() and w.rt._pass_lock.locked()
    left.set()
    running.join(WAIT_S)

    assert not running.is_alive()
    assert still_in_its_hook and waited >= limit_ms / 1000 * 0.9
    assert incomplete(w.log) == [
        {"space": w.sid, "reason": "busy", "withdrawn": 0, "kept": 0}
    ]
    assert read(w.fs, w.sid, w.a).name == "renamed"
    assert w.sid in w.rt._agents.leaving and not w.rt._pass_lock.locked()
    assert "cell.index_hook_failed" not in w.log.names()

    passes(w.rt)
    assert read(w.fs, w.sid, w.a).name == "renamed"
    leave_agent_space(w.rt, w.sid)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    assert len(incomplete(w.log)) == 1


def test_the_pass_lock_is_free_before_the_leave_goes_on(world, monkeypatch):
    w = world
    held = []
    erase = w.rt._agents.retirement._erase

    def during(*args):
        held.append((w.rt._pass_lock.locked(), w.rt._lock._is_owned()))
        return erase(*args)

    write, remove = w.fs.write_text, w.fs.remove

    def unlocked_write(*args, **kwargs):
        assert not w.rt._lock._is_owned() and not w.reg._db.in_transaction
        return write(*args, **kwargs)

    def unlocked_remove(*args, **kwargs):
        assert not w.rt._lock._is_owned() and not w.reg._db.in_transaction
        return remove(*args, **kwargs)

    monkeypatch.setattr(w.rt._agents.retirement, "_erase", during)
    monkeypatch.setattr(w.fs, "write_text", unlocked_write)
    monkeypatch.setattr(w.fs, "remove", unlocked_remove)
    leave_agent_space(w.rt, w.sid)
    assert held == [(True, False)]
    assert not w.rt._pass_lock.locked() and not w.rt._lock._is_owned()
    missing(w.fs, w.sid, path(w.a))


def test_a_runtime_closed_under_the_leave_reaches_the_caller(world, monkeypatch):
    w = world
    mine = crew(w, "second-worker")
    listing = w.rt._mirror.agent_listing
    closed = []

    def close_first(space):
        if not closed:
            closed.append(w.rt.close())
        return listing(space)

    monkeypatch.setattr(w.rt._mirror, "agent_listing", close_first)
    with pytest.raises(sqlite3.Error):
        leave_agent_space(w.rt, w.sid)
    assert closed == [True] and not w.rt._pass_lock.locked()
    for agent in mine:
        assert not read(w.fs, w.sid, agent).retired
    assert incomplete(w.log) == []


def test_a_pass_forgets_the_space_once_it_is_no_longer_listed(world, monkeypatch):
    w = world
    leave_agent_space(w.rt, w.sid)
    missing(w.fs, w.sid, path(w.a))
    leaving = w.rt._agents.leaving
    spaces = w.fs.spaces

    def offline():
        raise StorageError("offline")

    with monkeypatch.context() as m:
        m.setattr(w.fs, "spaces", offline)
        w.rt.run_once()
        assert leaving == {w.sid}
    w.rt.run_once()
    assert leaving == {w.sid}
    with monkeypatch.context() as m:
        m.setattr(
            w.fs, "spaces", lambda: tuple(s for s in spaces() if s.space_id != w.sid)
        )
        w.rt.run_once()
        assert leaving == set()
    passes(w.rt)
    w.sync()
    published(w, w.a)
    assert INCOMPLETE not in w.log.names()


def test_the_mark_of_one_space_does_not_reach_another_leave(world):
    w = world
    leave_agent_space(w.rt, "space-that-is-not-there")
    assert incomplete(w.log) == [] and present(w.fs, w.sid, path(w.a))
    w.rt.run_once()
    assert w.rt._agents.leaving == set()
    w.rt.update(w.a.cell_id, name="renamed")
    passes(w.rt)
    assert read(w.fs, w.sid, w.a).name == "renamed" and warnings(w.log) == []


def test_a_pass_that_dropped_the_mark_does_not_stop_the_leave(world, monkeypatch):
    w = world
    mine = crew(w, "second-worker")
    copies = w.rt._agents
    begin, spaces = copies.begin, w.fs.spaces
    leave = Leave(w, monkeypatch)
    dropped = []

    def begin_with_a_list_that_lacks_the_space():
        leave.start()
        assert w.rt._pass_lock.locked() and leave.thread.is_alive()
        with monkeypatch.context() as m:
            m.setattr(
                w.fs,
                "spaces",
                lambda: tuple(s for s in spaces() if s.space_id != w.sid),
            )
            begin()
        dropped.append(w.sid not in copies.leaving)

    monkeypatch.setattr(copies, "begin", begin_with_a_list_that_lacks_the_space)
    w.rt.run_once()
    leave.done()
    w.sync()

    assert dropped == [True] and copies.leaving == {w.sid}
    for agent in mine:
        for fs in (w.fs, w.peer, w.member):
            missing(fs, w.sid, path(agent))
        assert w.sid not in w.rt._cache.copies(agent.cell_id)
    assert not w.rt._cache.withdrawals()
    assert incomplete(w.log) == [] and "cell.pass_failed" not in w.log.names()
