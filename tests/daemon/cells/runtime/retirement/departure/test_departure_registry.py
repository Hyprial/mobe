"""In a leave nothing waits for the registry lock, and never under the runtime lock.

Another thread owns the real registry lock, as a registry command of this process
does; no answer of the registry is replaced. The clock of the leave is set on its
departure and the pause is the module function of the retirement package, replaced
here and put back by the fixture: a pause is one second of the five-second limit, so
no bound here is real time. In each pause the test notes whether the leaving thread
owns the runtime lock, and a second thread takes that lock without waiting and asks
``rt.lookup``. Every test asserts the exact number of pauses, so a leave that slept
for real instead of calling the replaced function fails its count. A held registry
lock is closed before the test itself makes a waiting call to the registry, which
would otherwise sit until the helper's own release timeout; the assertions that the
leave returned without either lock stay where they are.
"""

import json
import threading
from contextlib import ExitStack

import pytest

from mobe.core.domain.cells.runtime import retirement as retirement_module
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.retirement.departure.test_departure import (
    INCOMPLETE,
    crew,
    incomplete,
    passes,
    present,
    warnings,
)
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.identity.agents.registry.cleanup.test_forget_busy import lock_held

SECOND = 1000
LIMIT = 5
NOT_FREE = "the runtime lock was not free"


class Wait:
    """The clock and the pause of one runtime's leave; ``hold`` takes the registry lock.

    After *free_after* pauses the registry lock is given back. The pause replaces the
    module function, which the leave calls directly; ``restore`` puts the original back.
    """

    def __init__(self, rt, reg, cell_id, free_after):
        self.rt = rt
        self.reg = reg
        self.cell_id = cell_id
        self.free_after = free_after
        self.now = 0
        self.owned = []
        self.answers = []
        self.held = ExitStack()
        self.previous_pause = retirement_module._pause
        retirement_module._pause = self.pause
        departure = rt._agents.departure
        departure._now = lambda: self.now

    def restore(self):
        retirement_module._pause = self.previous_pause

    def hold(self):
        self.held.enter_context(lock_held(self.reg))

    def _lookup(self):
        if not self.rt._lock.acquire(blocking=False):
            self.answers.append(NOT_FREE)
            return
        try:
            self.answers.append(self.rt.lookup(self.cell_id))
        finally:
            self.rt._lock.release()

    def pause(self):
        self.owned.append(self.rt._lock._is_owned())
        other = threading.Thread(target=self._lookup)
        other.start()
        other.join()
        self.now += SECOND
        if len(self.owned) == self.free_after:
            self.held.close()


@pytest.fixture
def waits(world):
    made = []

    def make(rt, reg, free_after=None):
        made.append(Wait(rt, reg, world.a.cell_id, free_after))
        return made[-1]

    try:
        yield make
    finally:
        for wait in reversed(made):
            wait.restore()
            wait.held.close()


def living(w):
    return w.reg, w.rt, w.log, ()


def just_destroyed(w):
    """No pass has seen the record: the document is still the living one."""
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    return w.reg, w.rt, w.log, w.reg.cell_cleanups()


def retired_and_restarted(w, first_pass=True):
    """The retired cell comes from the cache of a reopened home."""
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    records = w.reg.cell_cleanups()
    w.rt.run_once()
    w.sync()
    assert read(w.member, w.sid, w.a).retired
    w.rt.close()
    w.reg.close()
    reg = w.registry()
    rt, log = w.start(reg)
    assert rt.lookup(w.a.cell_id).retired
    if first_pass:
        rt.run_once()
    return reg, rt, log, records


AGENTS = {
    "living": living,
    "just-destroyed": just_destroyed,
    "retired-after-a-restart": retired_and_restarted,
}


def all_withdrawn(w, reg, rt, records):
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert reg.cell_cleanups() == records and not rt._cache.withdrawals()


@pytest.mark.parametrize("free_after", [2, None], ids=["released", "never-released"])
@pytest.mark.parametrize("since", ["the-start", "the-read"])
@pytest.mark.parametrize("agent", sorted(AGENTS))
def test_a_busy_registry_is_asked_again_outside_the_runtime_lock(
    world, waits, monkeypatch, agent, since, free_after
):
    w = world
    reg, rt, log, records = AGENTS[agent](w)
    wait = waits(rt, reg, free_after)
    local = rt.lookup(w.a.cell_id)
    before = w.fs.read_text(w.sid, path(w.a))[0]
    noise = warnings(log)
    documents = rt._mirror.agent_documents
    asked = []

    def busy_after_the_read(space, cell_ids, writer_of, **options):
        results = documents(space, cell_ids, writer_of, **options)
        if not asked:
            wait.hold()
        asked.append(set(cell_ids))
        return results

    if since == "the-start":
        wait.hold()
    else:
        monkeypatch.setattr(rt._mirror, "agent_documents", busy_after_the_read)
    rt.leave_agent_space(w.sid)

    assert not rt._pass_lock.locked() and not rt._lock._is_owned()
    assert wait.owned == [False] * len(wait.owned)
    assert wait.answers == [local] * len(wait.owned)
    assert since == "the-start" or asked == [{w.a.cell_id}]
    if free_after:
        assert len(wait.owned) == free_after
        assert incomplete(log) == [] and warnings(log) == noise
    else:
        assert len(wait.owned) == LIMIT and wait.now == LIMIT * SECOND
        assert incomplete(log) == [
            {"space": w.sid, "reason": "registry-busy", "withdrawn": 0, "kept": 1}
        ]
        assert warnings(log) == noise + [INCOMPLETE]
        assert w.fs.read_text(w.sid, path(w.a))[0] == before
        assert not rt._cache.withdrawals()
        wait.held.close()
        rt.leave_agent_space(w.sid)
        assert len(wait.owned) == LIMIT and len(incomplete(log)) == 1
    all_withdrawn(w, reg, rt, records)


@pytest.mark.parametrize("busy", [False, True])
def test_before_the_first_pass_a_record_is_kept_and_counted(world, waits, busy):
    """Until a pass has read the membership, the holder answers for no record."""
    w = world
    reg, rt, log, records = retired_and_restarted(w, first_pass=False)
    wait = waits(rt, reg)
    before = w.fs.read_text(w.sid, path(w.a))[0]
    if busy:
        wait.hold()
    rt.leave_agent_space(w.sid)

    reason = "registry-busy" if busy else "membership-unknown"
    assert incomplete(log) == [
        {"space": w.sid, "reason": reason, "withdrawn": 0, "kept": 1}
    ]
    assert wait.owned == [False] * (LIMIT if busy else 0)
    assert w.fs.read_text(w.sid, path(w.a))[0] == before
    wait.held.close()
    assert reg.cell_cleanups() == records and not rt._cache.withdrawals()
    assert not rt._pass_lock.locked() and not rt._lock._is_owned()

    rt.leave_agent_space(w.sid, finished=True)
    rt.run_once()
    rt.leave_agent_space(w.sid)
    assert len(wait.owned) == (LIMIT if busy else 0) and len(incomplete(log)) == 1
    all_withdrawn(w, reg, rt, records)


def test_inside_a_withdrawal_that_has_begun_a_busy_registry_is_not_asked_again(
    world, waits, monkeypatch
):
    """The first Agent stays between its two steps; the second waits one pause and goes."""
    w = world
    first, second = sorted(crew(w, "second-worker"), key=lambda agent: agent.cell_id)
    wait = waits(w.rt, w.reg, free_after=1)
    write = w.fs.write_text
    blanked = []

    def busy_once_a_blank_landed(sid, ref, text, **options):
        written = write(sid, ref, text, **options)
        if text == "{}":
            if not blanked:
                wait.hold()
            blanked.append(ref)
        return written

    with monkeypatch.context() as m:
        m.setattr(w.fs, "write_text", busy_once_a_blank_landed)
        w.rt.leave_agent_space(w.sid)
    w.sync()

    assert len(blanked) == 2 and wait.owned == [False]
    assert incomplete(w.log) == [
        {"space": w.sid, "reason": "registry-busy", "withdrawn": 1, "kept": 1}
    ]
    assert json.loads(w.member.read_text(w.sid, path(first))[0]) == {}
    missing(w.member, w.sid, path(second))
    assert [(cid, sid) for cid, sid, *_ in w.rt._cache.withdrawals()] == [
        (first.cell_id, w.sid)
    ]
    assert not w.rt._pass_lock.locked() and not w.rt._lock._is_owned()

    w.rt.leave_agent_space(w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(first))
    assert not w.rt._cache.withdrawals() and len(incomplete(w.log)) == 1
    assert wait.owned == [False]


@pytest.mark.parametrize("since", ["its-question", "the-list"])
def test_a_record_of_another_space_costs_no_time_and_changes_no_reason(
    world, waits, monkeypatch, since
):
    """The destroyed Agent has its document in the first space only; the second is left.

    The registry lock is taken at the first question about a record, or once the list
    of records was given, and is not given back inside the limit.
    """
    w = world
    second = crew(w, "second-worker")[1]
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    w.rt.run_once()
    extra = w.fs.create_space(org_space_name("group-extra")).space_id
    passes(w.rt, 2)
    assert read(w.fs, w.sid, w.a).retired
    assert present(w.fs, extra, path(second))
    missing(w.fs, extra, path(w.a))
    here = {a.cell_id: w.fs.read_text(w.sid, path(a))[0] for a in (w.a, second)}
    noise = warnings(w.log)
    wait = waits(w.rt, w.reg)
    registry = w.rt._agents.departure.registry
    cleanups, current = registry.cell_cleanups, registry.cleanup_current
    listed, asked = [], []

    def busy_after_the_list(**how):
        found = cleanups(**how)
        if since == "the-list" and not listed:
            wait.hold()
        listed.append(found)
        return found

    def busy_at_the_first_question(found, **how):
        if since == "its-question" and not asked:
            wait.hold()
        asked.append(found.agent_id)
        return current(found, **how)

    with monkeypatch.context() as m:
        m.setattr(registry, "cell_cleanups", busy_after_the_list)
        m.setattr(registry, "cleanup_current", busy_at_the_first_question)
        w.rt.leave_agent_space(extra)

    busy = since == "the-list"
    assert incomplete(w.log) == [
        {"space": extra, "reason": "registry-busy", "withdrawn": 0, "kept": 1}
    ] * busy
    assert warnings(w.log) == noise + [INCOMPLETE] * busy
    assert listed == [(record,)] and asked == []
    assert wait.owned == [False] * (LIMIT * busy)
    assert wait.now == LIMIT * SECOND * busy
    assert not w.rt._pass_lock.locked() and not w.rt._lock._is_owned()
    if busy:
        assert present(w.fs, extra, path(second)) and not w.rt._cache.withdrawals()
        wait.held.close()
        w.rt.leave_agent_space(extra)
        assert len(wait.owned) == LIMIT and len(incomplete(w.log)) == 1
    missing(w.fs, extra, path(second))
    for agent in (w.a, second):
        assert w.fs.read_text(w.sid, path(agent))[0] == here[agent.cell_id]
    assert w.reg.cell_cleanups() == (record,) and not w.rt._cache.withdrawals()
