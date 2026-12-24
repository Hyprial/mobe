"""Each live check stands alone: without it, exactly its own test here fails."""

from mobe.core.domain.cells.runtime.agents import register_agents
from tests.daemon.cells.runtime.retirement.test_retirement import missing, path, read
from tests.daemon.cells.runtime.retirement.test_retirement import world as world


def test_a_record_copied_from_another_machine_changes_nothing(world):
    w = world
    before = read(w.fs, w.sid, w.a)
    assert w.reg.destroy(w.a.actor, cleanup_reason="destroyed")
    row = w.reg._db.execute(
        "SELECT * FROM lifecycle_resources WHERE resource_key=?",
        ("agent-cell-cleanup:" + w.a.agent_id,),
    ).fetchone()
    other = w.registry("other", "second")
    with other._db:
        other._db.execute("INSERT INTO lifecycle_resources VALUES(?,?,?,?)", tuple(row))
    (record,) = other.cell_cleanups()
    assert (record.machine, record.reason) == ("node", "destroyed")
    rt, log = w.start(other, "other-cache", w.peer)
    for _ in range(3):
        rt.run_once()
    w.sync()
    assert read(w.fs, w.sid, w.a) == before
    assert log.names().count("cell.cleanup_deferred") == 1
    assert "cell.pass_failed" not in log.names()


def test_exclusion_that_starts_between_read_and_write(world, monkeypatch):
    w = world
    before = read(w.fs, w.sid, w.a)
    assert w.reg.destroy(w.a.actor, cleanup_reason="destroyed")
    excluded = []
    w.rt._agents.publication.exclusions = lambda aid: tuple(excluded)
    write = w.rt._mirror.write

    def exclude_then_write(space, cell, expect, **checks):
        if cell.retired and not excluded:
            excluded.append(space.space_id)
        return write(space, cell, expect, **checks)

    with monkeypatch.context() as m:
        m.setattr(w.rt._mirror, "write", exclude_then_write)
        w.rt.run_once()
    assert excluded == [w.sid]
    assert read(w.fs, w.sid, w.a) == before
    assert w.log.names() == ["cell.cleanup_deferred"]
    for _ in range(2):
        w.rt.run_once()
    w.sync()
    missing(w.peer, w.sid, path(w.a))
    assert "cell.pass_failed" not in w.log.names()


def test_registration_just_before_the_local_cell_is_replaced(world, monkeypatch):
    w = world
    before = read(w.fs, w.sid, w.a)
    assert w.reg.destroy(w.a.actor, cleanup_reason="destroyed")
    retirement = w.rt._agents.retirement
    install = retirement._install
    copies = w.rt._cache.copies(w.a.cell_id)
    saved = w.rt._cache.load()

    def register_before_install(*args):
        assert read(w.fs, w.sid, w.a).retired
        w.reg.save(w.a)
        return install(*args)

    with monkeypatch.context() as m:
        m.setattr(retirement, "_install", register_before_install)
        w.rt.run_once()
    assert not w.reg.cell_cleanups()
    assert w.rt._cache.load() == saved
    assert w.rt._cache.copies(w.a.cell_id) == copies
    assert not w.rt.lookup(w.a.cell_id).retired
    assert w.log.names().count("cell.cleanup_deferred") == 1
    register_agents(w.rt, [w.reg.require("worker")])
    for _ in range(3):
        w.rt.run_once()
    w.sync()
    after = read(w.member, w.sid, w.a)
    assert not after.retired and after.revision > before.revision
    assert (after.name, after.members, after.params) == (
        before.name,
        before.members,
        before.params,
    )
    assert w.a.cell_id not in w.rt.dirty()
    assert w.log.names() == ["cell.cleanup_deferred", "cell.holder_conflict"]
