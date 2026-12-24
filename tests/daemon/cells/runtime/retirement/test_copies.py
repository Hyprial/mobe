"""The remembered copy belongs to one document node; another node's removal leaves it."""

from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.model import CellBinding, CellScope
from mobe.core.domain.cells.ports import CellSpec
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.runtime.ports import StorageError
from tests.daemon.cells.runtime.cell_runtime_support import (
    ORG,
    runtime,
    write_as_older_release,
)
from tests.daemon.cells.runtime.retirement.test_retirement import (
    missing,
    path,
    read,
    remove,
)
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.orgfs.coordinator.support import OWNER, Node

SPEC = CellSpec(
    kind="agent",
    scope=CellScope.of_org(),
    binding=CellBinding("subject", "a." + "b" * 26),
    name="worker",
    params={"agent.device": "node"},
)


@pytest.mark.parametrize("first", ["current", "old"])
def test_old_layout_withdrawal_keeps_the_current_copy(world, monkeypatch, first):
    w = world
    old = cell_path("agent", w.a.cell_id)
    write_as_older_release(w.fs, w.sid, old, encode(read(w.fs, w.sid, w.a)), OWNER)
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    documents = w.rt._mirror.agent_documents

    def ordered(space, cell_ids, writer_of, **options):
        results = documents(space, cell_ids, writer_of, **options)
        for cid, result in results.items():
            if isinstance(result, tuple):
                found = sorted(
                    result[1], key=lambda d: d.old_layout == (first == "old")
                )
                results[cid] = result[0], tuple(reversed(found)), result[2]
        return results

    seen = []

    def erase(cid, sid, node, *rest):
        seen.append("old" if node != w.fs.stat(w.sid, path(w.a)).node_id else "current")
        return real_erase(cid, sid, node, *rest)

    retirement = w.rt._agents.retirement
    real_erase, real_retire = retirement._erase, retirement._retire
    monkeypatch.setattr(w.rt._mirror, "agent_documents", ordered)
    monkeypatch.setattr(retirement, "_erase", erase)
    monkeypatch.setattr(
        retirement, "_retire", lambda *a: (seen.append("current"), real_retire(*a))[1]
    )
    w.rt.run_once()
    assert seen == [first, "current" if first == "old" else "old"]
    missing(w.fs, w.sid, old)
    assert read(w.fs, w.sid, w.a).retired
    stat = w.fs.stat(w.sid, path(w.a))
    assert w.rt._cache.copies(w.a.cell_id).get(w.sid) == (
        stat.node_id,
        str(stat.version),
    )
    assert w.log.names() == []


@pytest.mark.parametrize("remembered", ["removed", "other"])
def test_a_removal_found_finished_also_forgets_its_copy(world, remembered):
    w = world
    cid, sid = w.a.cell_id, w.sid
    stat = w.fs.stat(sid, path(w.a))
    copy = stat.node_id, str(stat.version)
    assert w.rt._cache.copies(cid)[sid] == copy
    remove(w.reg, w.a, "moved")
    w.rt._cache.begin_withdrawal(cid, sid, w.a.agent_id, *copy, path(w.a))
    w.fs.remove(sid, path(w.a), expect_version=stat.version)
    if remembered == "other":
        copy = "another-node", "1"
        w.rt._cache.set_copy(cid, sid, *copy)
    w.rt._agents.retirement.run(w.rt._pass_writer_of())
    assert not w.rt._cache.withdrawals()
    assert w.rt._cache.copies(cid).get(sid) == (copy if remembered == "other" else None)
    assert w.log.names() == []


@pytest.fixture
def lone(tmp_path):
    node = Node(OWNER, "origin", path_rules=CELL_PATH_RULES)
    started = []

    def start(name):
        rt, _ = runtime(tmp_path, node.fs, name=name, agent_holder=None)
        started.append(rt)
        return rt

    try:
        sid = node.fs.create_space(ORG).space_id
        yield SimpleNamespace(fs=node.fs, sid=sid, start=start)
    finally:
        for rt in started:
            rt.close()
        node.close()


@pytest.mark.parametrize("document", ["present", "absent", "lookup-fails"])
def test_without_a_holder_retirement_is_written_over_what_exists(
    lone, monkeypatch, document
):
    fs, sid = lone.fs, lone.sid
    first = lone.start("first")
    cell = first.ensure(SPEC)
    first.run_once()
    target = cell_path("agent", cell.cell_id, OWNER)
    assert not decode(fs.read_text(sid, target)[0]).retired
    if document == "absent":
        fs.remove(sid, target, expect_version=fs.stat(sid, target).version)
    rt = lone.start("second")
    assert rt._agents is None and not rt._cache.copies(cell.cell_id)
    local = rt.ensure(SPEC)
    gone = rt.retire(local.cell_id, expect_revision=local.revision)
    if document == "lookup-fails":
        listing = fs.listdir

        def down(space, ref, **options):
            if ref != "id:root":
                raise StorageError("offline")
            return listing(space, ref, **options)

        with monkeypatch.context() as m:
            m.setattr(fs, "listdir", down)
            rt.run_once()
        assert local.cell_id in rt.dirty()
        assert not decode(fs.read_text(sid, target)[0]).retired
    for _ in range(3):
        rt.run_once()
    assert local.cell_id not in rt.dirty()
    if document == "absent":
        missing(fs, sid, target)
    else:
        assert decode(fs.read_text(sid, target)[0]) == gone and gone.retired
