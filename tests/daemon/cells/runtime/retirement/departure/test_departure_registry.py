"""A leave never waits for the registry when it asks about a cleanup record.

Another thread owns the registry lock, as a registry command of this process does.
The Agent whose record cannot be asked stays and is counted; the leave ends at once.
Only a destroyed Agent is in the space here: the question whether a living Agent is
registered waits for that lock, in a leave as in every pass.
"""

import time
from contextlib import ExitStack

import pytest

from mobe.core.domain.cells.runtime import leave_agent_space
from tests.daemon.cells.runtime.retirement.departure.test_departure import (
    INCOMPLETE,
    incomplete,
    present,
    warnings,
)
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.identity.agents.registry.cleanup.test_forget_busy import PROMPT, lock_held


def destroyed(w, seen=True):
    """``worker`` is destroyed; with *seen* a pass has read its record and retired it."""
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    if seen:
        w.rt.run_once()
        w.sync()
        assert read(w.member, w.sid, w.a).retired
    return record


def kept_for_the_registry(w):
    assert incomplete(w.log) == [
        {"space": w.sid, "reason": "registry-busy", "withdrawn": 0, "kept": 1}
    ]
    assert warnings(w.log) == [INCOMPLETE]
    assert present(w.fs, w.sid, path(w.a)) and not w.rt._cache.withdrawals()
    assert not w.rt._pass_lock.locked() and not w.rt._lock._is_owned()


def withdrawn_afterwards(w, record):
    leave_agent_space(w.rt, w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,) and not w.rt._cache.withdrawals()
    assert len(incomplete(w.log)) == 1


def test_a_busy_registry_keeps_the_agent_whose_record_is_listed(world):
    w = world
    record = destroyed(w)
    with lock_held(w.reg):
        started = time.monotonic()
        leave_agent_space(w.rt, w.sid)
        assert time.monotonic() - started < PROMPT
    kept_for_the_registry(w)
    withdrawn_afterwards(w, record)


def test_a_registry_that_turns_busy_before_the_check_keeps_the_agent(
    world, monkeypatch
):
    w = world
    record = destroyed(w)
    documents = w.rt._mirror.agent_documents
    asked = []

    with ExitStack() as held:

        def busy_from_now_on(space, cell_ids, writer_of, **options):
            results = documents(space, cell_ids, writer_of, **options)
            if not asked:
                held.enter_context(lock_held(w.reg))
            asked.append(set(cell_ids))
            return results

        with monkeypatch.context() as m:
            m.setattr(w.rt._mirror, "agent_documents", busy_from_now_on)
            started = time.monotonic()
            leave_agent_space(w.rt, w.sid)
            assert time.monotonic() - started < PROMPT
    assert asked == [{w.a.cell_id}]
    kept_for_the_registry(w)
    withdrawn_afterwards(w, record)


@pytest.mark.parametrize("seen", [True, False])
def test_without_the_list_the_records_of_the_last_pass_stand_in(
    world, monkeypatch, seen
):
    w = world
    record = destroyed(w, seen)
    with monkeypatch.context() as m:
        m.setattr(w.rt._agents.registry, "cell_cleanups", lambda **how: None)
        leave_agent_space(w.rt, w.sid)
    w.sync()
    assert present(w.member, w.sid, path(w.a)) is (not seen)
    assert incomplete(w.log) == [] and warnings(w.log) == []
    assert w.reg.cell_cleanups() == (record,)
    if not seen:
        leave_agent_space(w.rt, w.sid)
        w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,) and incomplete(w.log) == []
