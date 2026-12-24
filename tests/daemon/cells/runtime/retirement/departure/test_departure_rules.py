"""One rule of the leave at a time: what may go, and what a pass leaves alone meanwhile.

Each test takes away one reason for a withdrawal and keeps the others: the device, the
place of the document, the mark between the two steps, a local cell that is retired.
The documents at the organization-cell and user-cell places are copies of our verified
Agent document under our Agent's cell id, not cells of those kinds: the leave chooses
by place, so nothing at those places may go, whatever it holds.

The last tests are about passes while a space is marked: they read no Agent document
there, a correction the mark stopped is not delayed, and no cleanup record is finished.
"""

import json
from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.runtime import leave_agent_space
from mobe.core.domain.cells.runtime.agents import register_agents
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.retirement.departure.test_departure import (
    INCOMPLETE,
    incomplete,
    passes,
    present,
    published,
    warnings,
)
from tests.daemon.cells.runtime.retirement.expiry.test_expiry import (
    DAY,
    T0,
    gone,
    retire,
)
from tests.daemon.cells.runtime.retirement.expiry.test_expiry import clock as clock
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.orgfs.coordinator.support import OWNER

CONFLICT = "cell.holder_conflict"


def from_the_second_device(w, **changes):
    """Our other device writes its own version of the document at the same place."""
    target = path(w.a)
    ours = read(w.fs, w.sid, w.a)
    theirs = replace(ours, revision=ours.revision + 1, **changes)
    w.peer.write_text(
        w.sid,
        target,
        encode(theirs),
        expect_version=w.peer.stat(w.sid, target).version,
    )
    w.sync()
    return ours, theirs


@pytest.mark.parametrize("destroyed", [False, True], ids=["living", "cleanup-record"])
def test_a_document_of_our_other_device_with_the_same_agent_id_stays(world, destroyed):
    w = world
    before = read(w.fs, w.sid, w.a)
    params = {key: before.param(key) for key in before.params}
    ours, theirs = from_the_second_device(
        w, params=params | {"agent.device": "second"}
    )
    if destroyed:
        assert w.reg.destroy("worker", cleanup_reason="destroyed")
    records = w.reg.cell_cleanups()
    assert len(records) == int(destroyed)
    assert all(record.machine == "node" for record in records)
    assert ours.param("agent.device") == "node"
    assert w.rt.lookup(w.a.cell_id).param("agent.device") == "node"

    leave_agent_space(w.rt, w.sid)
    w.sync()

    for fs in (w.fs, w.peer, w.member):
        assert read(fs, w.sid, w.a) == theirs
    assert not w.rt._cache.withdrawals() and w.reg.cell_cleanups() == records
    assert incomplete(w.log) == [] and warnings(w.log) == []


def test_nothing_at_the_organization_and_user_cell_places_goes(world):
    w = world
    cid = w.a.cell_id
    text = w.fs.read_text(w.sid, path(w.a))[0]
    places = [cell_path("org", cid), cell_path("user", cid)]
    for place in places:
        write_as_older_release(w.fs, w.sid, place, text, OWNER)
    w.sync()

    leave_agent_space(w.rt, w.sid)
    w.sync()

    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
        for place in places:
            assert fs.read_text(w.sid, place)[0] == text
    assert not w.rt._cache.withdrawals()
    assert incomplete(w.log) == [] and warnings(w.log) == []


def test_a_mark_that_goes_between_the_two_steps_stops_the_withdrawal(
    world, monkeypatch
):
    w = world
    write = w.fs.write_text
    texts = []

    def given_up_once_the_blank_landed(sid, ref, text, **options):
        written = write(sid, ref, text, **options)
        texts.append(text)
        if text == "{}":
            leave_agent_space(w.rt, w.sid, finished=True)
        return written

    with monkeypatch.context() as m:
        m.setattr(w.fs, "write_text", given_up_once_the_blank_landed)
        leave_agent_space(w.rt, w.sid)
    w.sync()

    assert texts == ["{}"]
    assert json.loads(w.member.read_text(w.sid, path(w.a))[0]) == {}
    assert [(cid, sid) for cid, sid, *_ in w.rt._cache.withdrawals()] == [
        (w.a.cell_id, w.sid)
    ]
    assert incomplete(w.log) == [
        {"space": w.sid, "reason": "storage", "withdrawn": 0, "kept": 1}
    ]
    assert w.sid not in w.rt._agents.leaving and not w.rt._pass_lock.locked()

    passes(w.rt)
    w.sync()
    published(w, w.a)
    assert not w.rt._cache.withdrawals() and warnings(w.log) == [INCOMPLETE]


def test_a_retired_local_cell_is_no_living_agent(world):
    """Registered again under the same id, but no pass has revived the local cell yet."""
    w = world
    cid = w.a.cell_id
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    w.sync()
    retired = read(w.member, w.sid, w.a)
    again = w.reg.create("worker", entity_token=w.a.entity_token)
    assert again.agent_id == w.a.agent_id and w.reg.cell_cleanups() == ()
    assert retired.retired and w.rt.lookup(cid).retired

    leave_agent_space(w.rt, w.sid)
    w.sync()

    for fs in (w.fs, w.peer, w.member):
        assert read(fs, w.sid, w.a) == retired
    assert not w.rt._cache.withdrawals()
    assert incomplete(w.log) == [] and warnings(w.log) == []

    leave_agent_space(w.rt, w.sid, finished=True)
    register_agents(w.rt, [again])
    passes(w.rt)
    w.sync()
    published(w, again)
    assert warnings(w.log) == []


def test_a_pass_reads_no_agent_document_in_a_space_being_left(world, monkeypatch):
    w = world
    scan = w.rt._mirror.scan
    scanned = []

    def recorded(space, kind, *args, **kwargs):
        scanned.append((space.space_id, kind))
        return scan(space, kind, *args, **kwargs)

    monkeypatch.setattr(w.rt._mirror, "scan", recorded)
    leave_agent_space(w.rt, w.sid)
    passes(w.rt)
    assert any(sid == w.sid and kind != "agent" for sid, kind in scanned)
    assert (w.sid, "agent") not in scanned
    assert warnings(w.log) == []

    leave_agent_space(w.rt, w.sid, finished=True)
    passes(w.rt)
    assert (w.sid, "agent") in scanned
    w.sync()
    published(w, w.a)


def test_a_correction_the_mark_stopped_is_not_delayed(world, monkeypatch):
    """The mark comes after the first check of the pass and before its write."""
    w = world
    cid = w.a.cell_id
    copies = w.rt._agents
    ours, theirs = from_the_second_device(w, name="theirs")
    commit = w.rt._commit_local
    marked = []

    def marked_meanwhile(*args, **kwargs):
        with w.rt._lock:
            copies.leaving.add(w.sid)
        marked.append(w.sid)
        return commit(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(w.rt, "_commit_local", marked_meanwhile)
        w.rt.run_once()
    w.sync()

    assert marked == [w.sid] and warnings(w.log) == [CONFLICT]
    assert read(w.member, w.sid, w.a) == theirs
    assert not copies.wait.active((cid, w.sid))
    assert (w.sid, cid) not in w.rt._blocked and (cid, w.sid) not in copies.deferred

    leave_agent_space(w.rt, w.sid, finished=True)
    w.rt.run_once()
    w.sync()
    corrected = read(w.member, w.sid, w.a)
    assert corrected.name == ours.name and corrected.revision > theirs.revision
    assert cid not in w.rt.dirty() and set(warnings(w.log)) == {CONFLICT}


@pytest.mark.parametrize("marked", ["its-space", "another-space"])
def test_no_cleanup_record_is_finished_while_a_space_is_being_left(
    world, clock, marked
):
    """In its own space the document has no remembered copy, so only the mark holds it."""
    w = world
    cid = w.a.cell_id
    record, retired = retire(w)
    if marked == "its-space":
        sid = w.sid
        w.rt._cache.drop_copy(cid, sid)
        with w.rt._lock:
            w.rt._agents.leaving.add(sid)
    else:
        sid = w.fs.create_space(org_space_name("group-later")).space_id
        leave_agent_space(w.rt, sid)
    clock[0] = T0 + 30 * DAY

    passes(w.rt)

    assert w.rt._agents.leaving == {sid}
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == retired
    assert present(w.fs, w.sid, path(w.a)) is (marked == "its-space")

    leave_agent_space(w.rt, sid, finished=True)
    passes(w.rt)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    gone(w.reg, w.rt, cid)
    assert "cell.pass_failed" not in w.log.names()
