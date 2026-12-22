"""Durable adoption order, registry failures, read-only rank and conflict timing."""

from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import encode
from tests.daemon.cells.runtime.cell_runtime_support import (
    authority_for,
    write_as_older_release,
)
from tests.daemon.cells.runtime.holder.test_rows import CID, SPEC, PowerLoss
from tests.daemon.cells.runtime.holder.test_rows import world as world


@pytest.mark.parametrize("retire", [False, True])
def test_unreadable_registry_keeps_pending_write(world, retire):
    w = world
    rt = w.start(repair=True)
    c = w.seed(rt)
    pending = rt.retire(CID) if retire else rt.update(CID, name="pending")
    before = w.cache.copies(CID)
    w.held = None
    for _ in range(2):
        rt.run_once()
        assert w.read() == c and w.cache.copies(CID) == before
        assert w.cache.load()[CID] == (pending, True)
    rt.close()
    rt = w.start(repair=True)
    rt.run_once()
    assert w.read() == c and CID in rt.dirty()
    w.held = True
    rt.run_once()
    assert w.read() == pending and not rt.dirty()


@pytest.mark.parametrize("holder", [False, True], ids=["reader", "holder"])
@pytest.mark.parametrize("step", ["put", "set_copy"])
def test_first_adoption_order_survives_crash(world, monkeypatch, holder, step):
    w = world
    c = w.seed(w.start("peer"))
    version = w.fs.stat(w.space, w.path).version
    w.held = holder
    rt = w.start()
    events = []

    def intercept(method):
        original = getattr(w.cache, method)

        def stop(*args, **kwargs):
            result = original(*args, **kwargs)
            events.append(method)
            if step == method:
                raise PowerLoss
            return result

        monkeypatch.setattr(w.cache, method, stop)

    intercept("put")
    intercept("set_copy")
    with pytest.raises(PowerLoss):
        rt.run_once()
    assert events == (["put"] if step == "put" else ["put", "set_copy"])
    assert w.cache.load()[CID] == (c, False)
    assert (w.space in w.cache.copies(CID)) == (step == "set_copy")
    rt.close()
    again = w.start()
    again.run_once()
    assert again.lookup(CID) == c and not again.dirty()
    assert w.cache.copies(CID)[w.space][1] == str(version)
    assert w.fs.stat(w.space, w.path).version == version


@pytest.mark.parametrize(
    "revision, delta, wins", [(2, 1, False), (3, -1, False), (3, 1, True)]
)
def test_clean_reader_respects_revision_then_rank(world, revision, delta, wins):
    w = world
    c = w.seed(w.start("peer"))
    local = replace(c, revision=3)
    w.put(local)
    w.held = False
    rt = w.start()
    rt.run_once()
    assert rt.lookup(CID) == local
    remote = replace(
        c, revision=revision, name="remote", updated_at_ms=c.updated_at_ms + delta
    )
    node = w.put(remote)
    rt.run_once()
    assert rt.lookup(CID) == (remote if wins else local)
    assert not rt.dirty() and w.read() == remote
    assert w.cache.copies(CID)[w.space] == (node.node_id, str(node.version))


def _correct(w, rt, revision):
    local = rt.lookup(CID)
    w.put(replace(local, name="different", revision=revision))
    rt.run_once()
    assert w.read().revision == revision + 1 and w.read().name == local.name
    rt.run_once()
    assert not rt.dirty()


def test_successful_corrections_keep_doubling(world):
    w = world
    rt = w.start()
    w.seed(rt)
    _correct(w, rt, 2)
    w.now += 5000
    _correct(w, rt, 4)
    w.put(replace(rt.lookup(CID), name="another", revision=6))
    w.now += 9999
    rt.run_once()
    assert w.read().name == "another" and w.warnings() == 2
    w.now += 1
    rt.run_once()
    assert w.read().revision == 7 and w.warnings() == 3


def test_edits_after_conflict_wait_do_not_rearm_it(world):
    w = world
    rt = w.start()
    w.seed(rt)
    _correct(w, rt, 2)
    w.now += 5000
    for name in ("first", "second"):
        edited = rt.update(CID, name=name)
        rt.run_once()
        assert w.read() == edited and not rt.dirty() and w.warnings() == 1


def test_twenty_quiet_minutes_restart_at_five_seconds(world):
    w = world
    rt = w.start()
    w.seed(rt)
    _correct(w, rt, 2)
    w.now += 5000
    _correct(w, rt, 4)
    w.now += 1_200_000
    _correct(w, rt, 6)
    w.put(replace(rt.lookup(CID), name="again", revision=8))
    w.now += 4999
    rt.run_once()
    assert w.read().revision == 8
    w.now += 1
    rt.run_once()
    assert w.read().revision == 9 and w.warnings() == 4


def test_two_copied_homes_bound_writes_in_one_hour(world, monkeypatch):
    w = world
    homes = [w.start("first"), w.start("second")]
    for rt, name in zip(homes, ("one", "two"), strict=True):
        rt.ensure(SPEC)
        rt.update(CID, name=name)
        rt.run_once()
    real = w.fs.write_text
    writes = []

    def count(*args, **kwargs):
        writes.append(w.now)
        return real(*args, **kwargs)

    monkeypatch.setattr(w.fs, "write_text", count)
    for _ in range(720):
        w.now += 5000
        for rt in homes:
            rt.run_once()
    assert 2 <= len(writes) < 30
    assert [rt.lookup(CID).name for rt in homes] == ["one", "two"]


def test_verified_other_authority_is_blocked_on_stale_write(world, monkeypatch):
    w = world
    rt = w.start()
    c = w.seed(rt)
    other = authority_for("user:other")
    monkeypatch.setattr(rt, "_writer_bindings", lambda: {other: w.fs.author})
    edit = rt.update(CID, name="owner edit")
    before = w.cache.copies(CID)
    foreign = replace(c, authority=other, name="foreign", revision=5)
    w.put(foreign)
    rt.run_once()
    assert w.read() == foreign and rt.lookup(CID) == edit and CID in rt.dirty()
    assert w.cache.copies(CID) == before and not w.warnings()
    assert [
        fields["reason"]
        for _, event, fields in w.log.events
        if event == "cell.document_blocked"
    ] == ["foreign-authority"]


def test_unverified_copy_alone_never_triggers_repair(world):
    w = world
    c = w.seed(w.start("peer"))
    w.fs.remove(w.space, w.path)
    w.fs.invite(w.space, "user:other", "rw")
    write_as_older_release(w.fs, w.space, w.path, encode(c), "user:other")
    rt = w.start(repair=True)
    for _ in range(2):
        rt.run_once()
        assert rt.lookup(CID) is None and not w.cache.copies(CID) and not rt.dirty()
        assert w.fs.read_text(w.space, w.path)[0] == encode(c)
