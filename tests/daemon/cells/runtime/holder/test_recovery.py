"""Repair delays, first writes and concurrent creation in organization storage."""

from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import CellBinding
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.domain.cells.runtime.places import cell_documents, writer_directories
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _Node
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.holder.test_rows import CID, SPEC, unavailable
from tests.daemon.cells.runtime.holder.test_rows import world as world

SECOND = replace(SPEC, binding=CellBinding.subject("a.worker02"), name="second")


def test_new_dirty_agent_retries_first_write_without_repair_delay(world, monkeypatch):
    w = world
    rt = w.start(repair=True)
    c = rt.ensure(SPEC)
    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "write_text", unavailable)
        rt.run_once()
    assert CID in rt.dirty() and "cell.write_failed" in w.log.names()
    rt.run_once()
    assert not rt.dirty() and w.read() == c


def test_repair_delay_is_local_to_one_agent_in_one_space(world):
    w = world
    other = w.fs.create_space(org_space_name("group-second")).space_id
    rt = w.start(repair=True)
    second = rt.ensure(SECOND)
    w.seed(rt)
    path = cell_path("agent", second.cell_id, w.fs.author)
    w.fs.invite(w.space, "user:other", "rw")
    w.now += 6000
    for _ in range(2):
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.path, "{}", "user:other")
        rt.run_once()
    assert w.fs.read_text(w.space, w.path)[0] == "{}"
    edited = rt.update(CID, name="held")
    healthy = rt.update(second.cell_id, name="healthy")
    rt.run_once()
    assert decode(w.fs.read_text(w.space, path)[0]) == healthy
    assert w.read(other) == edited and rt.dirty() == {CID}
    assert w.fs.read_text(w.space, w.path)[0] == "{}"
    w.now += 12000
    rt.run_once()
    assert w.read() == edited and not rt.dirty()


def test_unknown_pair_skips_scan_and_missing_but_other_agent_converges(
    world, monkeypatch
):
    w = world
    rt = w.start(repair=True)
    healthy = rt.ensure(SECOND)
    c = w.seed(rt)
    before = w.cache.copies(CID)
    w.put(replace(c, revision=5))
    monkeypatch.setattr(
        rt._documents,
        "tend",
        lambda *args: {CID: "unknown", healthy.cell_id: "present"},
    )
    change = rt.update(healthy.cell_id, name="ready")
    rt.run_once()
    assert rt.lookup(CID) == c and w.cache.copies(CID) == before
    assert not rt.dirty()
    w.fs.remove(w.space, w.path)
    rt.run_once()
    assert not rt.dirty() and w.cache.copies(CID) == before
    assert (
        decode(
            w.fs.read_text(w.space, cell_path("agent", change.cell_id, w.fs.author))[0]
        )
        == change
    )


def test_space_listing_failure_blocks_even_first_adoption(world, monkeypatch):
    w = world
    rt = w.start(repair=True)
    w.seed(rt)
    peer = w.start("peer")
    peer.run_once()
    other = peer.ensure(SECOND)
    peer.run_once()
    updated = rt.update(CID, name="pending")
    original = w.fs.listdir
    failures = []

    def fail_once(*args, **kwargs):
        if not failures:
            failures.append(True)
            raise StorageError("unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(w.fs, "listdir", fail_once)
    rt.run_once()
    assert failures and rt.lookup(other.cell_id) is None and CID in rt.dirty()
    rt.run_once()
    assert rt.lookup(other.cell_id) == other and w.read() == updated


@pytest.mark.parametrize("code", ["ambiguous-path", "already-exists"])
def test_create_collision_rereads_before_refresh(world, monkeypatch, code):
    w = world
    rt = w.start()
    c = rt.ensure(SPEC)
    real = w.fs.write_text
    calls = []

    def collide(sid, path, text, **kwargs):
        calls.append(kwargs)
        if kwargs.get("create_only"):
            real(sid, path, encode(replace(c, name="peer", revision=5)), **kwargs)
            raise StorageError(code)
        return real(sid, path, text, **kwargs)

    monkeypatch.setattr(w.fs, "write_text", collide)
    monkeypatch.setattr(rt, "_read_spaces", lambda: None)
    rt.run_once()
    assert len(calls) == 2 and "expect_version" in calls[-1]
    assert w.read() == rt.lookup(CID) == replace(c, revision=6)
    assert w.warnings() == 1 and "cell.write_failed" not in w.log.names()


def test_doubled_directory_converges_after_racing_creation(world, monkeypatch):
    w = world
    rt = w.start(repair=True)
    cells = sorted([rt.ensure(SPEC), rt.ensure(SECOND)], key=lambda c: c.cell_id)
    cid = cells[1].cell_id
    edited = rt.update(cid, name="owner edit")
    real = w.fs.write_text
    writes = []

    def rows():
        dirs = writer_directories(w.fs, w.space, "agent", w.fs.author, w.fs.author)
        return cell_documents(w.fs, w.space, dirs).get(cid, [])

    def race(sid, path, text, **kwargs):
        result = real(sid, path, text, **kwargs)
        writes.append(path)
        if len(writes) == 1:
            parent = w.fs.stat(sid, "cells/agent").node_id
            spare = "dir-peer"
            w.fs._space(sid).nodes[spare] = _Node(
                node_id=spare,
                parent=parent,
                name=w.fs.author.split(":")[1],
                kind="dir",
                version="1",
                modified_by=w.fs.author,
            )
            peer = replace(edited, name="other", revision=5)
            real(sid, f"id:{spare}/{cid}.json", encode(peer), create_only=True)
        return result

    monkeypatch.setattr(w.fs, "write_text", race)
    rt.run_once()
    assert len(rows()) == 2
    for _ in range(5):
        w.now += 5000
        rt.run_once()
    assert len(rows()) == 1 and not rt.dirty()
    winner = decode(w.fs.read_text(w.space, f"id:{rows()[0].node_id}")[0])
    assert rt.lookup(cid) == winner == replace(edited, revision=6)
    count = len(writes)
    for _ in range(5):
        w.now += 60000
        rt.run_once()
    assert len(writes) == count and len(rows()) == 1 and not rt.dirty()
