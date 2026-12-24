"""Before a leave, this device takes its own Agent documents out of that one space.

Storage is the replicated store of the other retirement tests, so a member and a
second device of the owner see what is left. ``leave_agent_space`` is the function
the organization module gets injected; the tests call it the way a leave does: once
before the leave request, and with ``finished`` when the leave ends or is given up.
"""

import json
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.model import CellBinding
from mobe.core.domain.cells.ports import CellSpec
from mobe.core.domain.cells.runtime import leave_agent_space
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import (
    runtime,
    write_as_older_release,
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

INCOMPLETE = "cell.leave_withdrawal_incomplete"
MEMBER = "user:member"


def crew(w, *names):
    """``worker`` and more published Agents of this device."""
    agents = [w.a]
    for name in names:
        agent = w.reg.create(name)
        w.publish(agent)
        agents.append(agent)
    return agents


def passes(rt, count=4):
    for _ in range(count):
        rt.run_once()


def present(fs, sid, target):
    return any(
        row.path == target and not row.deleted
        for row in fs.listdir(sid, "id:root", recursive=True)
    )


def warnings(log):
    return [event for level, event, _ in log.events if level == "warn"]


def incomplete(log):
    return [fields for _, event, fields in log.events if event == INCOMPLETE]


def node_of(w, agent):
    return "id:" + str(w.fs.stat(w.sid, path(agent)).node_id)


def published(w, agent, rt=None):
    """A member reads the living document and this device has nothing left to write."""
    rt = rt or w.rt
    doc = read(w.member, w.sid, agent)
    assert not doc.retired and doc.name == agent.actor
    assert agent.cell_id not in rt.dirty()
    assert w.sid in rt._cache.copies(agent.cell_id)
    return doc


@pytest.fixture
def others(world, tmp_path):
    """A second device of the owner and another member, each with one Agent document.

    The member's document names a device called like ours. This device adopted the
    other device's Agent as a reader, so only the registry tells the two apart.
    """
    w = world
    second = w.registry("second", "second")
    peer, _ = w.start(second, "second-cache", w.peer)
    helper = second.create("helper")
    w.publish(helper, peer)
    guest_rt, _ = runtime(
        tmp_path,
        w.member,
        name="member-cache",
        documents=CellDocuments(w.member, MEMBER),
    )
    try:
        guest = guest_rt.ensure(
            CellSpec(
                kind="agent",
                binding=CellBinding.subject("a." + "c" * 26),
                name="guest",
                params={"agent.device": "node"},
            )
        )
        guest_rt.run_once()
        assert guest.cell_id not in guest_rt.dirty()
        w.sync()
        w.rt.run_once()
        peer.run_once()
        assert w.rt.lookup(helper.cell_id).param("agent.device") == "second"
        assert peer.lookup(w.a.cell_id).param("agent.device") == "node"
        yield SimpleNamespace(
            second=second,
            peer=peer,
            helper=helper,
            guest=cell_path("agent", guest.cell_id, MEMBER),
        )
    finally:
        guest_rt.close()


def test_every_document_of_this_device_goes_and_no_other(world, others):
    w = world
    mine = crew(w, "second-worker", "third-worker")
    stores = (w.fs, w.peer, w.member)
    members = [fs.members(w.sid) for fs in stores]
    helper = read(w.fs, w.sid, others.helper)
    guest = w.fs.read_text(w.sid, others.guest)[0]
    noise = warnings(w.log)

    leave_agent_space(w.rt, w.sid)
    w.sync()

    for fs in stores:
        for agent in mine:
            missing(fs, w.sid, path(agent))
        assert read(fs, w.sid, others.helper) == helper
        assert fs.read_text(w.sid, others.guest)[0] == guest
    assert [fs.members(w.sid) for fs in stores] == members
    assert not w.rt._cache.withdrawals()
    for agent in mine:
        assert w.sid not in w.rt._cache.copies(agent.cell_id)
        assert not any(key == (agent.cell_id, w.sid) for key in w.rt._agents.written)
    assert w.sid in w.rt._agents.leaving and not w.rt._pass_lock.locked()
    assert warnings(w.log) == noise and incomplete(w.log) == []

    passes(w.rt)
    others.peer.run_once()
    w.sync()
    for agent in mine:
        missing(w.member, w.sid, path(agent))
        local = w.rt.lookup(agent.cell_id)
        assert local is not None and not local.retired
        assert agent.cell_id not in w.rt.dirty()
    assert read(w.member, w.sid, others.helper) == helper
    assert w.member.read_text(w.sid, others.guest)[0] == guest
    assert warnings(w.log) == noise


def test_the_second_device_leaves_with_its_own_documents_only(world, others):
    w = world
    ours = read(w.fs, w.sid, w.a)
    leave_agent_space(others.peer, w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(others.helper))
        assert read(fs, w.sid, w.a) == ours
        assert present(fs, w.sid, others.guest)
    passes(w.rt)
    w.sync()
    assert read(w.member, w.sid, w.a) == ours


def test_another_organization_keeps_its_documents_and_is_still_written(world):
    w = world
    extra = w.fs.create_space(org_space_name("group-extra")).space_id
    passes(w.rt, 2)
    there = read(w.fs, extra, w.a)
    leave_agent_space(w.rt, w.sid)
    missing(w.fs, w.sid, path(w.a))
    assert read(w.fs, extra, w.a) == there
    w.rt.update(w.a.cell_id, name="renamed")
    passes(w.rt)
    assert read(w.fs, extra, w.a).name == "renamed"
    assert w.a.cell_id not in w.rt.dirty()
    missing(w.fs, w.sid, path(w.a))
    assert warnings(w.log) == []


def test_a_leave_that_is_given_up_publishes_again(world):
    w = world
    mine = crew(w, "second-worker")
    before = {agent.cell_id: read(w.fs, w.sid, agent) for agent in mine}
    leave_agent_space(w.rt, w.sid)
    passes(w.rt)
    for agent in mine:
        missing(w.fs, w.sid, path(agent))

    leave_agent_space(w.rt, w.sid, finished=True)
    assert w.sid not in w.rt._agents.leaving
    passes(w.rt)
    w.sync()
    for agent in mine:
        doc = published(w, agent)
        old = before[agent.cell_id]
        assert doc.revision >= old.revision
        assert (doc.members, doc.params) == (old.members, old.params)
    assert not w.rt._cache.withdrawals() and warnings(w.log) == []


@pytest.mark.parametrize("ending", ["entered-again", "given-up"])
@pytest.mark.parametrize("fault", ["read", "blank", "remove"])
def test_one_failing_document_keeps_one_agent(world, monkeypatch, fault, ending):
    w = world
    mine = crew(w, "second-worker", "third-worker")
    target, rest = mine[1], (mine[0], mine[2])
    before = read(w.fs, w.sid, target)
    node = node_of(w, target)
    method = {"read": "read_text_snapshot", "blank": "write_text", "remove": "remove"}[
        fault
    ]
    with monkeypatch.context() as m:
        call = getattr(w.fs, method)

        def offline(sid, ref, *args, **kwargs):
            if ref == node:
                raise StorageError("offline")
            return call(sid, ref, *args, **kwargs)

        m.setattr(w.fs, method, offline)
        leave_agent_space(w.rt, w.sid)
    w.sync()

    for agent in rest:
        missing(w.member, w.sid, path(agent))
        assert w.sid not in w.rt._cache.copies(agent.cell_id)
    text = w.member.read_text(w.sid, path(target))[0]
    if fault == "remove":
        assert json.loads(text) == {}
    else:
        assert decode(text) == before
    journal = [(cid, sid) for cid, sid, *_ in w.rt._cache.withdrawals()]
    assert journal == ([] if fault == "read" else [(target.cell_id, w.sid)])
    assert w.sid in w.rt._cache.copies(target.cell_id)
    assert incomplete(w.log) == [
        {"space": w.sid, "reason": "storage", "withdrawn": 2, "kept": 1}
    ]
    assert warnings(w.log) == [INCOMPLETE]

    if ending == "entered-again":
        leave_agent_space(w.rt, w.sid)
        w.sync()
        for fs in (w.fs, w.peer, w.member):
            missing(fs, w.sid, path(target))
        assert w.sid not in w.rt._cache.copies(target.cell_id)
    else:
        leave_agent_space(w.rt, w.sid, finished=True)
        passes(w.rt)
        w.sync()
        for agent in mine:
            published(w, agent)
    assert not w.rt._cache.withdrawals()
    assert warnings(w.log) == [INCOMPLETE]


def test_a_listing_that_fails_ends_the_step_for_the_caller(world, monkeypatch):
    w = world
    before = read(w.fs, w.sid, w.a)

    def offline(*args, **kwargs):
        raise StorageError("offline")

    with monkeypatch.context() as m:
        m.setattr(w.fs, "listdir", offline)
        with pytest.raises(StorageError):
            leave_agent_space(w.rt, w.sid)
    assert not w.rt._pass_lock.locked() and w.sid in w.rt._agents.leaving
    assert read(w.fs, w.sid, w.a) == before and not w.rt._cache.withdrawals()
    assert warnings(w.log) == []
    leave_agent_space(w.rt, w.sid, finished=True)
    passes(w.rt)
    assert read(w.fs, w.sid, w.a) == before and warnings(w.log) == []


@pytest.mark.parametrize(
    ("step", "withdrawn", "kept"), [(1200, 2, 1), (3000, 0, 3), (900, 3, 0)]
)
def test_one_time_limit_for_all_documents(world, step, withdrawn, kept):
    w = world
    mine = crew(w, "second-worker", "third-worker")
    now = [-step]

    def clock():
        now[0] += step
        return now[0]

    w.rt._agents.departure._now = clock
    leave_agent_space(w.rt, w.sid)
    left = [agent for agent in mine if present(w.fs, w.sid, path(agent))]
    assert len(left) == kept
    assert incomplete(w.log) == (
        [{"space": w.sid, "reason": "time-limit", "withdrawn": withdrawn, "kept": kept}]
        if kept
        else []
    )
    for agent in left:
        assert not read(w.fs, w.sid, agent).retired
        assert w.sid in w.rt._cache.copies(agent.cell_id)
    assert not w.rt._cache.withdrawals() and not w.rt._pass_lock.locked()


@pytest.mark.parametrize("written", [True, False])
def test_a_destroyed_agent_loses_its_document_and_keeps_its_record(world, written):
    w = world
    cid = w.a.cell_id
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    if written:
        w.rt.run_once()
        w.sync()
    assert read(w.member, w.sid, w.a).retired is written
    local = w.rt.lookup(cid)

    leave_agent_space(w.rt, w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,)
    assert w.rt.lookup(cid) == local
    assert not w.rt._cache.copies(cid) and not w.rt._cache.withdrawals()
    passes(w.rt)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,)
    assert warnings(w.log) == []


def test_a_withdrawn_retirement_document_is_not_written_again(world):
    w = world
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    w.rt.run_once()
    leave_agent_space(w.rt, w.sid)
    leave_agent_space(w.rt, w.sid, finished=True)
    passes(w.rt)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(w.a.cell_id).retired
    assert warnings(w.log) == []


def test_both_layouts_go(world):
    w = world
    old = cell_path("agent", w.a.cell_id)
    write_as_older_release(w.fs, w.sid, old, encode(read(w.fs, w.sid, w.a)), OWNER)
    w.sync()
    assert present(w.member, w.sid, old) and present(w.member, w.sid, path(w.a))
    leave_agent_space(w.rt, w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, old)
        missing(fs, w.sid, path(w.a))
    assert not w.rt._cache.withdrawals() and not w.rt._cache.copies(w.a.cell_id)
    assert warnings(w.log) == [] and incomplete(w.log) == []


def test_only_the_old_layout_goes_too(world):
    w = world
    old = cell_path("agent", w.a.cell_id)
    write_as_older_release(w.fs, w.sid, old, encode(read(w.fs, w.sid, w.a)), OWNER)
    w.fs.remove(w.sid, path(w.a), expect_version=w.fs.stat(w.sid, path(w.a)).version)
    leave_agent_space(w.rt, w.sid)
    w.sync()
    missing(w.member, w.sid, old)
    missing(w.member, w.sid, path(w.a))
    assert not w.rt._cache.withdrawals() and incomplete(w.log) == []


def test_an_unverified_document_and_a_bare_blank_stay(world):
    w = world
    other = w.reg.create("other")
    w.publish(other)
    forged = cell_path("agent", w.a.cell_id)
    write_as_older_release(
        w.fs, w.sid, forged, encode(read(w.fs, w.sid, w.a)), MEMBER
    )
    bare = path(other)
    w.fs.write_text(w.sid, bare, "{}", expect_version=w.fs.stat(w.sid, bare).version)
    leave_agent_space(w.rt, w.sid)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    assert decode(w.member.read_text(w.sid, forged)[0]).cell_id == w.a.cell_id
    assert json.loads(w.member.read_text(w.sid, bare)[0]) == {}
    assert not w.rt._cache.withdrawals() and incomplete(w.log) == []


def test_an_excluded_agent_is_finished_and_not_published_by_a_given_up_leave(
    world, monkeypatch
):
    w = world
    other = w.reg.create("other")
    w.publish(other)
    w.rt._agents.publication.exclusions = (
        lambda aid: (w.sid,) if aid == w.a.agent_id else ()
    )

    def offline(*args, **kwargs):
        raise StorageError("offline")

    with monkeypatch.context() as m:
        m.setattr(w.fs, "remove", offline)
        w.rt.run_once()
    assert json.loads(w.fs.read_text(w.sid, path(w.a))[0]) == {}
    assert [(cid, sid) for cid, sid, *_ in w.rt._cache.withdrawals()] == [
        (w.a.cell_id, w.sid)
    ]
    noise = warnings(w.log)

    leave_agent_space(w.rt, w.sid)
    w.sync()
    for agent in (w.a, other):
        missing(w.member, w.sid, path(agent))
    assert not w.rt._cache.withdrawals() and incomplete(w.log) == []

    leave_agent_space(w.rt, w.sid, finished=True)
    passes(w.rt)
    w.sync()
    published(w, other)
    missing(w.member, w.sid, path(w.a))
    assert warnings(w.log) == noise


def test_a_runtime_without_a_holder_withdraws_nothing(world, tmp_path):
    w = world
    rt, log = runtime(
        tmp_path, w.member, name="plain", documents=CellDocuments(w.member, MEMBER)
    )
    try:
        cell = rt.ensure(
            CellSpec(
                kind="agent", binding=CellBinding.subject("a." + "d" * 26), name="guest"
            )
        )
        rt.run_once()
        target = cell_path("agent", cell.cell_id, MEMBER)
        assert present(w.member, w.sid, target)
        leave_agent_space(rt, w.sid)
        leave_agent_space(rt, w.sid, finished=True)
        rt.run_once()
        assert present(w.member, w.sid, target) and INCOMPLETE not in log.names()
    finally:
        rt.close()


@pytest.mark.parametrize("stayed", [True, False])
def test_only_a_document_that_stayed_keeps_the_record_until_the_space_is_back(
    world, clock, monkeypatch, stayed
):
    w = world
    cid = w.a.cell_id
    record, retired = retire(w)
    node = node_of(w, w.a)
    with monkeypatch.context() as m:
        call = w.fs.read_text_snapshot

        def offline(sid, ref, *args, **kwargs):
            if stayed and ref == node:
                raise StorageError("offline")
            return call(sid, ref, *args, **kwargs)

        m.setattr(w.fs, "read_text_snapshot", offline)
        leave_agent_space(w.rt, w.sid)
    assert present(w.fs, w.sid, path(w.a)) is stayed
    assert (w.sid in w.rt._cache.copies(cid)) is stayed
    leave_agent_space(w.rt, w.sid, finished=True)
    clock[0] = T0 + 30 * DAY
    spaces = w.fs.spaces
    with monkeypatch.context() as m:
        m.setattr(
            w.fs, "spaces", lambda: tuple(s for s in spaces() if s.space_id != w.sid)
        )
        passes(w.rt)
        if stayed:
            assert w.reg.cell_cleanups() == (record,)
            assert w.rt.lookup(cid) == retired
        else:
            gone(w.reg, w.rt, cid)
    passes(w.rt)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    gone(w.reg, w.rt, cid)
    assert "cell.pass_failed" not in w.log.names()


def test_joining_again_publishes_the_living_agents_only(world, monkeypatch):
    w = world
    other = w.reg.create("other")
    w.publish(other)
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    leave_agent_space(w.rt, w.sid)
    w.sync()
    for agent in (w.a, other):
        missing(w.member, w.sid, path(agent))
    spaces = w.fs.spaces
    with monkeypatch.context() as m:
        m.setattr(
            w.fs, "spaces", lambda: tuple(s for s in spaces() if s.space_id != w.sid)
        )
        leave_agent_space(w.rt, w.sid, finished=True)
        passes(w.rt)
        assert other.cell_id not in w.rt.dirty()
    passes(w.rt)
    w.sync()
    published(w, other)
    missing(w.member, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,)
    assert incomplete(w.log) == [] and "cell.pass_failed" not in w.log.names()


def test_a_withdrawal_stopped_between_its_two_steps_counts_as_kept(world, monkeypatch):
    w = world
    target, other = crew(w, "second-worker")
    node = node_of(w, target)
    write = w.fs.write_text

    def destroyed_meanwhile(sid, ref, text, **options):
        written = write(sid, ref, text, **options)
        if ref == node and text == "{}":
            assert w.reg.destroy(target.actor, cleanup_reason="destroyed")
        return written

    with monkeypatch.context() as m:
        m.setattr(w.fs, "write_text", destroyed_meanwhile)
        leave_agent_space(w.rt, w.sid)
    w.sync()

    (record,) = w.reg.cell_cleanups()
    missing(w.member, w.sid, path(other))
    assert json.loads(w.member.read_text(w.sid, path(target))[0]) == {}
    assert [(cid, sid) for cid, sid, *_ in w.rt._cache.withdrawals()] == [
        (target.cell_id, w.sid)
    ]
    assert incomplete(w.log) == [
        {"space": w.sid, "reason": "storage", "withdrawn": 1, "kept": 1}
    ]

    leave_agent_space(w.rt, w.sid)
    w.sync()
    for fs in (w.fs, w.peer, w.member):
        missing(fs, w.sid, path(target))
    assert not w.rt._cache.withdrawals() and len(incomplete(w.log)) == 1
    assert w.reg.cell_cleanups() == (record,)
