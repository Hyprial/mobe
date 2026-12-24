"""A remembered version may suppress a read only after its cell is durable.
A source device must continue to follow the destination through the ordinary scan.
"""

from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.runtime.agents import register_agents
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.orgfs.coordinator.support import OWNER


class Crash(BaseException):
    pass


@pytest.mark.parametrize(
    "cut", ["before-put", "after-put", "before-set_copy", "after-set_copy", "committed"]
)
def test_restart_with_restored_registry_after_local_save_crash(world, monkeypatch, cut):
    w = world
    cid, sid = w.a.cell_id, w.sid
    cache = w.rt._cache
    before = cache.load()[cid], cache.copies(cid)[sid]
    restored = w.registry("restored")
    w.reg._db.backup(restored._db)
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    target = w.rt if cut == "committed" else cache
    method = "_publish" if cut == "committed" else cut.split("-")[1]
    save = getattr(target, method)

    def interrupt(*args, **kwargs):
        if cut.startswith("after-"):
            save(*args, **kwargs)
        raise Crash(cut)

    with monkeypatch.context() as m:
        m.setattr(target, method, interrupt)
        with pytest.raises(Crash, match=cut):
            w.rt.run_once()
    compact = read(w.fs, sid, w.a)
    assert compact.retired
    stat = w.fs.stat(sid, path(w.a))
    w.rt.close()
    restarted, log = w.start(restored)
    assert restarted._cache.path == cache.path and cache.path.is_file()
    actual = restarted._cache.load()[cid], restarted._cache.copies(cid)[sid]
    committed = (compact, False), (stat.node_id, str(stat.version))
    assert actual == (committed if cut == "committed" else before)
    register_agents(restarted, [restored.require("worker")])
    for _ in range(3):
        restarted.run_once()
    w.sync()
    after = read(w.member, sid, w.a)
    assert not after.retired and after.revision > compact.revision
    assert after.name == w.a.actor and after.param("agent.device") == w.a.machine
    assert not restarted.dirty() and "cell.pass_failed" not in log.names()


def move(w):
    second = w.registry("second", "second")
    peer, _ = w.start(second, "second-cache", w.peer)
    second.save(replace(w.a, machine="second"))
    assert w.reg.destroy("worker", cleanup_reason="moved")
    register_agents(peer, [second.require("worker")])
    peer.update(w.a.cell_id, name="worker-on-b")
    for _ in range(3):
        peer.run_once()
    w.sync()
    assert read(w.fs, w.sid, w.a).param("agent.device") == "second"
    return second, peer


def test_source_follows_move_rename_retirement_and_return(world, monkeypatch):
    w = world
    cid = w.a.cell_id
    second, peer = move(w)

    def follow(name, retired=False):
        w.sync()
        expected = read(w.member, w.sid, w.a)
        assert expected.param("agent.device") == "second"
        assert expected.name == name and expected.retired == retired
        w.rt.run_once()
        assert w.rt.index().get(cid) == w.rt.lookup(cid) == expected
        assert (cid, w.sid) not in w.rt._agents.deferred

    follow("worker-on-b")
    calls = []
    snapshot = w.fs.read_text_snapshot

    def count(*args, **kwargs):
        calls.append(args)
        return snapshot(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(w.fs, "read_text_snapshot", count)
        for _ in range(3):
            w.rt.run_once()
        assert not calls
    now = peer._agents.wait._now() + 5000
    monkeypatch.setattr(peer._agents.wait, "_now", lambda: now)
    peer.update(cid, name="renamed-on-b")
    peer.run_once()
    follow("renamed-on-b")
    assert second.destroy("worker", cleanup_reason="destroyed")
    peer.run_once()
    follow("", retired=True)
    assert w.log.names().count("cell.cleanup_deferred") == 1
    w.reg.save(w.a)
    assert not w.reg.cell_cleanups()
    w.publish(w.a)
    peer.run_once()
    w.sync()
    returned = read(w.member, w.sid, w.a)
    assert not returned.retired and returned.param("agent.device") == "node"
    assert peer.lookup(cid) == w.rt.lookup(cid) == returned


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "not-listed"])
def test_old_device_restored_from_a_backup_after_a_move_to_a_new_id(world, listed):
    """The backup is older than the move, so it holds no cleanup record. Only a backup
    that lists the old Agent brings the old id back, as a document of the old device.
    Without it no document returns, and the old device keeps the cell in its own cache
    as it has since the move. The Agent on the new device has another id and never changes.
    """
    w = world
    cid = w.a.cell_id
    live = read(w.fs, w.sid, w.a)
    backup = w.registry("restored")
    if listed:
        w.reg._db.backup(backup._db)
    second = w.registry("second", "second")
    peer, peer_log = w.start(second, "second-cache", w.peer)
    moved = second.create("worker")
    assert moved.agent_id != w.a.agent_id
    register_agents(peer, [moved])
    peer.run_once()
    w.sync()
    assert w.reg.destroy("worker", cleanup_reason="moved")
    for _ in range(3):
        w.rt.run_once()
        w.sync()
    missing(w.member, w.sid, path(w.a))
    there = read(w.member, w.sid, moved)
    assert not there.retired and there.param("agent.device") == "second"
    w.rt.close()
    rt, log = w.start(backup)
    assert [agent.agent_id for agent in backup.list()] == [w.a.agent_id] * listed
    assert backup.cell_cleanups() == ()
    if listed:
        register_agents(rt, [backup.require("worker")])
    for _ in range(3):
        rt.run_once()
        peer.run_once()
        w.sync()
    for fs in (w.fs, w.peer, w.member):
        assert read(fs, w.sid, moved) == there
        if listed:
            assert read(fs, w.sid, w.a) == live
        else:
            missing(fs, w.sid, path(w.a))
    assert rt.lookup(cid) == live and cid in rt.index().cells
    assert rt.lookup(moved.cell_id) == peer.lookup(moved.cell_id) == there
    assert [agent.agent_id for agent in second.list()] == [moved.agent_id]
    assert backup.cell_cleanups() == () and not rt.dirty() and not peer.dirty()
    assert log.names() == [] and peer_log.names() == []


@pytest.mark.parametrize("destroyed", [False, True])
def test_the_source_cannot_register_a_moved_agent_from_an_old_snapshot(world, destroyed):
    w = world
    second, peer = move(w)
    if destroyed:
        assert second.destroy("worker", cleanup_reason="destroyed")
        peer.run_once()
        w.sync()
    w.rt.run_once()
    current = read(w.fs, w.sid, w.a)
    assert current.param("agent.device") == "second" and current.retired == destroyed
    with pytest.raises(CellError) as refused:
        register_agents(w.rt, [w.a])
    assert refused.value.code == "not-authority"
    for _ in range(3):
        w.rt.run_once()
        peer.run_once()
    w.sync()
    assert read(w.member, w.sid, w.a) == w.rt.lookup(w.a.cell_id) == current


def test_other_device_stamp_does_not_hide_an_old_copy_reappearing(world):
    w = world
    original = read(w.fs, w.sid, w.a)
    move(w)
    w.rt.run_once()
    assert w.rt.lookup(w.a.cell_id).param("agent.device") == "second"
    w.fs.write_text(
        w.sid,
        path(w.a),
        encode(original),
        expect_version=w.fs.stat(w.sid, path(w.a)).version,
    )
    w.rt.run_once()
    missing(w.fs, w.sid, path(w.a))


@pytest.mark.parametrize("fault", ["records", "current", "listing", "read"])
def test_failed_cleanup_read_blocks_adoption_only_for_this_pass(
    world, monkeypatch, fault
):
    w = world
    cid = w.a.cell_id
    before = w.rt.lookup(cid)
    move(w)
    target, method = {
        "records": (w.rt._agents.registry, "cell_cleanups"),
        "current": (w.rt._agents.registry, "cleanup_current"),
        "listing": (w.rt._mirror, "agent_listing"),
        "read": (w.fs, "read_text_snapshot"),
    }[fault]
    original = getattr(target, method)
    errors = []

    def fail_once(*args, **kwargs):
        if not errors:
            errors.append(True)
            raise StorageError("offline")
        return original(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(target, method, fail_once)
        w.rt.run_once()
        assert errors and w.rt.lookup(cid) == before
        if fault in ("listing", "read"):
            assert (cid, w.sid) in w.rt._agents.deferred
    w.rt.run_once()
    assert w.rt.lookup(cid) == read(w.fs, w.sid, w.a)
    assert w.rt.lookup(cid).name == "worker-on-b"


def test_cleanup_that_cannot_start_adopts_nothing_of_ours(world, monkeypatch):
    w = world
    cid = w.a.cell_id
    assert w.reg.destroy("worker", cleanup_reason="moved")
    rt, log = w.start(w.reg, "fresh")
    target, step = rt._agents, "write_spaces"
    original = target.write_spaces
    errors = []

    def fail_once(*args, **kwargs):
        if not errors:
            errors.append(True)
            raise StorageError("offline")
        return original(*args, **kwargs)

    monkeypatch.setattr(target, step, fail_once)
    rt.run_once()
    assert errors and rt.lookup(cid) is None and not rt._cache.copies(cid)
    assert read(w.fs, w.sid, w.a).param("agent.device") == "node"
    rt.run_once()
    missing(w.fs, w.sid, path(w.a))
    assert rt.lookup(cid) is None and log.names().count("cell.cleanup_deferred") == 1


@pytest.mark.parametrize("late", [False, True], ids=["before", "after"])
def test_our_conflicting_document_waits_without_being_adopted(world, monkeypatch, late):
    w = world
    cid = w.a.cell_id
    live = read(w.fs, w.sid, w.a)
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    retired = w.rt.lookup(cid)
    assert retired.retired
    wait = w.rt._agents.wait
    now = wait._now()
    monkeypatch.setattr(wait, "_now", lambda: now)
    wait.attempted((cid, w.sid))
    conflict = replace(live, revision=retired.revision + 1)
    cleanup = w.rt._agents.retirement.run

    def arrive(writer_of):
        if late:
            cleanup(writer_of)
        w.fs.write_text(
            w.sid,
            path(w.a),
            encode(conflict),
            expect_version=w.fs.stat(w.sid, path(w.a)).version,
        )
        if not late:
            cleanup(writer_of)

    with monkeypatch.context() as m:
        m.setattr(w.rt._agents.retirement, "run", arrive)
        w.rt.run_once()
    assert w.rt.index().get(cid) == retired
    w.rt.run_once()
    assert w.rt.lookup(cid) == retired and read(w.fs, w.sid, w.a) == conflict
    now += 5000
    w.rt.run_once()
    assert read(w.fs, w.sid, w.a).retired
    assert w.rt.lookup(cid).revision > conflict.revision


@pytest.mark.parametrize("old", [False, True], ids=["current", "old"])
@pytest.mark.parametrize(
    ("device", "register", "adopt"),
    [
        ("node", False, False),
        ("", False, False),
        (42, False, False),
        ("second", False, True),
        ("node", True, True),
    ],
)
def test_adoption_after_cleanup(world, monkeypatch, old, device, register, adopt):
    w = world
    cid = w.a.cell_id
    live = replace(read(w.fs, w.sid, w.a), params={"agent.device": device})
    assert w.reg.destroy("worker", cleanup_reason="moved")
    w.rt.run_once()
    missing(w.fs, w.sid, path(w.a))
    rt, log = w.start(w.reg, "fresh")
    cleanup = rt._agents.retirement.run
    arrivals = []

    def arrive(writer_of):
        cleanup(writer_of)
        if register:
            w.reg.save(w.a)
        if old:
            write_as_older_release(
                w.fs, w.sid, cell_path("agent", cid), encode(live), OWNER
            )
        else:
            w.fs.write_text(w.sid, path(w.a), encode(live), create_only=True)
        arrivals.append(cid)

    monkeypatch.setattr(rt._agents.retirement, "run", arrive)
    rt.run_once()
    assert arrivals == [cid] and "cell.pass_failed" not in log.names()
    assert rt.lookup(cid) == rt.index().get(cid) == (live if adopt else None)
    if not adopt:
        assert cid not in rt._cache.load() and not rt._cache.copies(cid)


def test_absent_cleanup_document_does_not_block_a_late_arrival(world, monkeypatch):
    w = world
    cid = w.a.cell_id
    assert w.reg.destroy("worker", cleanup_reason="moved")
    w.rt.run_once()
    second = w.registry("second", "second")
    second.save(replace(w.a, machine="second"))
    peer, _ = w.start(second, "second-cache", w.peer)
    w.sync()
    listing = w.rt._mirror.agent_listing

    def arrive_after_listing(space):
        rows = listing(space)
        assert all(cid not in layout for layout in rows)
        register_agents(peer, [second.require("worker")])
        peer.update(cid, name="late")
        peer.run_once()
        w.sync()
        return rows

    monkeypatch.setattr(w.rt._mirror, "agent_listing", arrive_after_listing)
    w.rt.run_once()
    assert w.rt.lookup(cid).name == "late"
    assert (cid, w.sid) not in w.rt._agents.deferred
