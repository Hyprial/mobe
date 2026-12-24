"""Thirty days from the time in the cleanup record, then withdrawal, then deletion.

The registry clock is injected. Storage is the replicated store of the other
retirement tests, so a member and a second device of the owner see each step.
"""

import json
from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.runtime.agents import register_agents
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.domain.cells.runtime.mirror import DocumentDeferred
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.retirement.test_retirement import (
    missing,
    path,
    read,
    remove,
)
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.cells.runtime.retirement.test_retirement_handoff import move
from tests.daemon.orgfs.coordinator.support import OWNER

DAY = 86_400_000
T0 = 1_800_000_000_000
PREFIX = "agent-cell-cleanup:"


@pytest.fixture
def clock(world, monkeypatch):
    now = [T0]
    monkeypatch.setattr(world.reg, "_clock", lambda: now[0])
    return now


def passes(rt, n=3):
    for _ in range(n):
        rt.run_once()


def gone(reg, rt, cid):
    assert reg.cell_cleanups() == ()
    assert rt.lookup(cid) is None and cid not in rt.index().cells
    assert cid not in rt._cache.load() and not rt._cache.copies(cid)
    assert not rt._cache.withdrawals() and cid not in rt.dirty()
    assert not any(key[0] == cid for key in rt._agents.written)


def retire(w):
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    (record,) = w.reg.cell_cleanups()
    assert record.recorded_at_ms == T0
    w.rt.run_once()
    w.sync()
    retired = read(w.member, w.sid, w.a)
    assert retired.retired and w.rt.lookup(w.a.cell_id) == retired
    return record, retired


def test_document_goes_after_thirty_days_and_the_rest_a_pass_later(world, clock):
    w = world
    cid = w.a.cell_id
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY - 1
    passes(w.rt)
    w.sync()
    assert read(w.member, w.sid, w.a) == read(w.peer, w.sid, w.a) == retired
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == retired
    clock[0] += 1
    w.rt.run_once()
    w.sync()
    for fs in (w.fs, w.member, w.peer):
        missing(fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == retired
    assert not w.rt._cache.withdrawals() and not w.rt._cache.copies(cid)
    generation = w.rt.index().generation
    w.rt.run_once()
    gone(w.reg, w.rt, cid)
    assert w.rt.index().generation > generation
    passes(w.rt)
    w.sync()
    for fs in (w.fs, w.member, w.peer):
        missing(fs, w.sid, path(w.a))
    assert w.log.names() == []


def test_rewrite_and_restart_do_not_move_the_time(world, clock):
    w = world
    live = read(w.fs, w.sid, w.a)
    record, retired = retire(w)
    clock[0] = T0 + 29 * DAY
    target = path(w.a)
    first = w.fs.stat(w.sid, target).version
    second = w.fs.write_text(w.sid, target, encode(live), expect_version=first).version
    w.rt.run_once()
    again = read(w.fs, w.sid, w.a)
    assert again.retired and w.fs.stat(w.sid, target).version not in (first, second)
    w.rt.close()
    w.reg.close()
    reg = w.registry()
    reg._clock = lambda: clock[0]
    rt, log = w.start(reg)
    assert reg.cell_cleanups() == (record,)
    clock[0] = T0 + 30 * DAY - 1
    passes(rt)
    assert read(w.fs, w.sid, w.a) == again and reg.cell_cleanups() == (record,)
    clock[0] += 1
    passes(rt, 2)
    w.sync()
    missing(w.member, w.sid, target)
    gone(reg, rt, w.a.cell_id)
    assert log.names() == []


@pytest.mark.parametrize(
    "value", [0, -1, None, str(T0), float(T0), True, T0 + 40 * DAY]
)
def test_unusable_time_never_expires(world, clock, value):
    w = world
    record, retired = retire(w)
    key = PREFIX + w.a.agent_id
    with w.reg._lock, w.reg._db:
        (payload,) = w.reg._db.execute(
            "SELECT payload FROM lifecycle_resources WHERE resource_key=?", (key,)
        ).fetchone()
        data = json.loads(payload)
        if value is None:
            del data["recordedAtMs"]
        else:
            data["recordedAtMs"] = value
        w.reg._db.execute(
            "UPDATE lifecycle_resources SET payload=? WHERE resource_key=?",
            (json.dumps(data), key),
        )
    clock[0] = T0 + 35 * DAY
    passes(w.rt)
    assert read(w.fs, w.sid, w.a) == retired == w.rt.lookup(w.a.cell_id)
    assert len(w.reg.cell_cleanups()) == 1
    assert w.log.names().count("cell.cleanup_deferred") <= 1
    assert "cell.pass_failed" not in w.log.names()


def test_clock_ahead_only_withdraws_early(world, clock):
    w = world
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    clock[0] = T0 + 31 * DAY
    w.rt.run_once()
    w.sync()
    missing(w.member, w.sid, path(w.a))
    w.rt.run_once()
    gone(w.reg, w.rt, w.a.cell_id)
    assert w.log.names() == []


UNLISTED = ("not-listed", "left", "refused", "pending-elsewhere")


@pytest.mark.parametrize(
    "case",
    ["spaces-unavailable", "listing-fails", "read-fails", "undecodable", *UNLISTED],
)
def test_unfinished_space_keeps_cell_and_record(world, clock, monkeypatch, case):
    w = world
    cid = w.a.cell_id
    name = org_space_name("group-extra")
    extra = w.fs.create_space(name).space_id
    passes(w.rt, 2)
    assert not read(w.fs, extra, w.a).retired
    record, retired = retire(w)
    assert read(w.fs, extra, w.a).retired
    clock[0] = T0 + 30 * DAY
    target = path(w.a)
    spaces, listdir = w.fs.spaces, w.fs.listdir
    documents = w.rt._mirror.agent_documents

    def down(*args, **kwargs):
        raise StorageError("offline")

    def listing(sid, *args, **kwargs):
        if sid == extra:
            raise StorageError("offline")
        return listdir(sid, *args, **kwargs)

    def unstable(space, todo, *args, **kwargs):
        if space.space_id == extra:
            return {c: DocumentDeferred("unstable") for c in todo}
        return documents(space, todo, *args, **kwargs)

    if case == "undecodable":
        w.fs.write_text(
            extra, target, "not a cell", expect_version=w.fs.stat(extra, target).version
        )
    elif case == "pending-elsewhere":
        node, version = w.rt._cache.copies(cid)[extra]
        w.rt._cache.drop_copy(cid, extra)
        w.rt._cache.begin_withdrawal(cid, extra, w.a.agent_id, node, version, target)
    there = w.fs.read_text(extra, target)[0]
    with monkeypatch.context() as m:
        if case == "spaces-unavailable":
            m.setattr(w.fs, "spaces", down)
        elif case == "listing-fails":
            m.setattr(w.fs, "listdir", listing)
        elif case == "read-fails":
            m.setattr(w.rt._mirror, "agent_documents", unstable)
        elif case == "left":
            m.setattr(w.rt._spaces, "_left_orgs", lambda: (name,))
        elif case == "refused":
            m.setitem(w.fs._refused_spaces, extra, ("unavailable", {"spaceId": extra}))
            m.delitem(w.fs._spaces, extra)
            assert extra not in {s.space_id for s in w.fs.spaces()}
            with pytest.raises(Exception, match="unavailable"):
                w.fs.listdir(extra, "id:root")
        elif case in UNLISTED:
            m.setattr(
                w.fs,
                "spaces",
                lambda: tuple(s for s in spaces() if s.space_id != extra),
            )
        passes(w.rt)
        assert w.reg.cell_cleanups() == (record,)
        assert w.rt.lookup(cid) == retired == w.rt.index().get(cid)
        if case == "spaces-unavailable":
            assert read(w.fs, w.sid, w.a) == retired
        else:
            missing(w.fs, w.sid, target)
        assert w.log.names().count("cell.cleanup_deferred") == int(case not in UNLISTED)
    assert w.fs.read_text(extra, target)[0] == there
    if case == "undecodable":
        w.fs.remove(extra, target, expect_version=w.fs.stat(extra, target).version)
    passes(w.rt)
    w.sync()
    missing(w.fs, extra, target)
    missing(w.member, w.sid, target)
    gone(w.reg, w.rt, cid)
    assert "cell.pass_failed" not in w.log.names()


def test_both_layouts_go_at_expiry(world, clock):
    w = world
    cid = w.a.cell_id
    live = read(w.fs, w.sid, w.a)
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    write_as_older_release(w.fs, w.sid, cell_path("agent", cid), encode(live), OWNER)
    w.rt.run_once()
    w.sync()
    for target in (path(w.a), cell_path("agent", cid)):
        missing(w.member, w.sid, target)
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == retired
    w.rt.run_once()
    gone(w.reg, w.rt, cid)
    assert w.log.names() == []


def test_copy_of_another_device_in_an_unlisted_space_waits_for_the_space(
    world, clock, monkeypatch
):
    w = world
    cid = w.a.cell_id
    move(w)
    (record,) = w.reg.cell_cleanups()
    w.rt.run_once()
    foreign = w.rt.lookup(cid)
    assert foreign.param("agent.device") == "second" and w.rt._cache.copies(cid)
    clock[0] = T0 + 30 * DAY
    with monkeypatch.context() as m:
        m.setattr(w.fs, "spaces", lambda: ())
        passes(w.rt)
        assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == foreign
    passes(w.rt)
    assert w.reg.cell_cleanups() == () and w.rt.lookup(cid) == foreign
    assert read(w.fs, w.sid, w.a) == foreign


def test_space_joined_later_gets_nothing_and_does_not_wait(world, clock):
    w = world
    retire(w)
    later = w.fs.create_space(org_space_name("group-later")).space_id
    clock[0] = T0 + 30 * DAY
    passes(w.rt, 2)
    gone(w.reg, w.rt, w.a.cell_id)
    passes(w.rt)
    missing(w.fs, later, path(w.a))
    missing(w.fs, w.sid, path(w.a))
    assert w.log.names() == []


def test_document_removed_by_someone_else_does_not_hold_the_record(world, clock):
    w = world
    cid = w.a.cell_id
    retire(w)
    target = path(w.a)
    w.fs.remove(w.sid, target, expect_version=w.fs.stat(w.sid, target).version)
    clock[0] = T0 + 30 * DAY - 1
    passes(w.rt)
    assert w.rt._cache.copies(cid) and w.rt.lookup(cid).retired
    clock[0] += 1
    passes(w.rt, 2)
    gone(w.reg, w.rt, cid)
    missing(w.fs, w.sid, target)


def test_replica_offline_since_before_the_retirement_merges_into_the_removal(
    world, clock
):
    w = world
    live = read(w.peer, w.sid, w.a)
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    clock[0] = T0 + 30 * DAY
    w.rt.run_once()
    assert read(w.peer, w.sid, w.a) == read(w.member, w.sid, w.a) == live
    w.sync()
    for fs in (w.fs, w.member, w.peer):
        missing(fs, w.sid, path(w.a))
    passes(w.rt, 2)
    gone(w.reg, w.rt, w.a.cell_id)
    w.sync()
    missing(w.member, w.sid, path(w.a))


def test_offline_edit_of_the_withdrawn_document_never_returns_a_cell(world, clock):
    w = world
    cid = w.a.cell_id
    target = path(w.a)
    live = read(w.peer, w.sid, w.a)
    record, retired = retire(w)
    clock[0] = T0 + 30 * DAY
    w.rt.run_once()
    w.peer.write_text(
        w.sid, target, encode(replace(live, name="edited-offline", revision=99))
    )
    w.sync()
    passes(w.rt)
    w.sync()
    left = {
        fs.read_text(w.sid, row.path)[0]
        for fs in (w.fs, w.member, w.peer)
        for row in fs.listdir(w.sid, "id:root", recursive=True)
        if row.path == target and not row.deleted
    }
    assert len(left) <= 1
    for content in left:
        with pytest.raises(CellError):
            decode(content)
    kept = bool(left)
    assert w.reg.cell_cleanups() == ((record,) if kept else ())
    assert w.rt.lookup(cid) == (retired if kept else None)
    assert w.log.names().count("cell.cleanup_deferred") == int(kept)
    assert "cell.pass_failed" not in w.log.names()


@pytest.mark.parametrize("reason", ["moved", None, "rollback", "rotate"])
def test_other_reasons_withdraw_at_once_and_keep_the_record_thirty_days(
    world, clock, reason
):
    w = world
    cid = w.a.cell_id
    live = read(w.fs, w.sid, w.a)
    remove(w.reg, w.a, reason)
    (record,) = w.reg.cell_cleanups()
    assert record.reason != "destroyed" and record.recorded_at_ms == T0
    successor = None
    if reason == "rotate":
        successor = w.reg.require("worker")
        w.publish(successor)
    passes(w.rt, 2)
    missing(w.fs, w.sid, path(w.a))
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == live
    clock[0] = T0 + 10 * DAY
    write_as_older_release(w.fs, w.sid, cell_path("agent", cid), encode(live), OWNER)
    passes(w.rt, 2)
    missing(w.fs, w.sid, cell_path("agent", cid))
    clock[0] = T0 + 30 * DAY - 1
    passes(w.rt)
    assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == live
    clock[0] += 1
    w.rt.run_once()
    gone(w.reg, w.rt, cid)
    passes(w.rt)
    w.sync()
    missing(w.member, w.sid, path(w.a))
    if successor is not None:
        assert not read(w.member, w.sid, successor).retired
        assert w.rt.lookup(successor.cell_id) is not None
    assert w.log.names() == []


def test_cell_of_another_device_stays_and_only_the_record_goes(world, clock):
    w = world
    cid = w.a.cell_id
    second, peer = move(w)
    (record,) = w.reg.cell_cleanups()
    w.rt.run_once()
    foreign = w.rt.lookup(cid)
    assert foreign.param("agent.device") == "second" and w.rt._cache.copies(cid)
    clock[0] = T0 + 30 * DAY - 1
    passes(w.rt)
    assert w.reg.cell_cleanups() == (record,)
    generation = w.rt.index().generation
    clock[0] += 1
    passes(w.rt)
    assert w.reg.cell_cleanups() == ()
    assert w.rt.index().generation == generation
    assert w.rt.lookup(cid) == w.rt.index().get(cid) == foreign
    assert cid in w.rt._cache.load() and w.rt._cache.copies(cid)
    w.sync()
    assert read(w.member, w.sid, w.a) == foreign
    peer.update(cid, name="still-followed")
    now = peer._agents.wait._now() + 5000
    peer._agents.wait._now = lambda: now
    peer.run_once()
    w.sync()
    w.rt.run_once()
    assert w.rt.lookup(cid).name == "still-followed"
    assert "cell.pass_failed" not in w.log.names()


NOT_ONLY_OURS = {
    "no-device": {},
    "empty-device": {"agent.device": ""},
    "device-not-text": {"agent.device": 42},
    "ours-and-another-device": None,
}


@pytest.mark.parametrize("case", sorted(NOT_ONLY_OURS))
def test_verified_document_that_is_not_plainly_ours_stays_and_keeps_the_record(
    world, clock, case
):
    w = world
    cid = w.a.cell_id
    live = read(w.fs, w.sid, w.a)
    record, retired = retire(w)
    params = NOT_ONLY_OURS[case]
    if params is None:
        old = cell_path("agent", cid)
        other = replace(
            live, params={"agent.device": "second"}, revision=retired.revision + 1
        )
        write_as_older_release(w.fs, w.sid, old, encode(other), OWNER)
        kept = {path(w.a): retired, old: other}
    else:
        changed = replace(live, params=params, revision=retired.revision + 1)
        w.fs.write_text(
            w.sid,
            path(w.a),
            encode(changed),
            expect_version=w.fs.stat(w.sid, path(w.a)).version,
        )
        kept = {path(w.a): changed}
    for now in (T0 + 30 * DAY, T0 + 400 * DAY):
        clock[0] = now
        passes(w.rt)
        w.sync()
        found = {
            row.path: decode(w.member.read_text(w.sid, row.path)[0])
            for row in w.member.listdir(w.sid, "id:root", recursive=True)
            if row.path in kept and not row.deleted
        }
        assert found == kept
        assert w.reg.cell_cleanups() == (record,) and w.rt.lookup(cid) == retired
    assert w.log.names() == ["cell.cleanup_deferred"]


def test_nobody_else_deletes_the_retirement_record(world, clock):
    w = world
    record, retired = retire(w)
    second = w.registry("second", "second")
    second._clock = lambda: T0 + 400 * DAY
    peer, log = w.start(second, "second-cache", w.peer)
    passes(peer)
    w.sync()
    assert read(w.member, w.sid, w.a) == retired == peer.lookup(w.a.cell_id)
    assert w.reg.cell_cleanups() == (record,) and "cell.pass_failed" not in log.names()


def test_registered_again_on_day_29_stays(world, clock):
    w = world
    record, retired = retire(w)
    clock[0] = T0 + 29 * DAY
    same = w.reg.create("worker", entity_token=w.a.entity_token)
    assert not w.reg.cell_cleanups()
    register_agents(w.rt, [same])
    passes(w.rt)
    clock[0] = T0 + 31 * DAY
    passes(w.rt)
    w.sync()
    live = read(w.member, w.sid, same)
    assert not live.retired and live.revision > retired.revision
    assert w.rt.lookup(w.a.cell_id) == live and w.log.names() == []
