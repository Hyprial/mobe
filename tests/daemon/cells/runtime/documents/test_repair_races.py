"""Agent repair must protect the version and the holder at each mutation."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.documents import CellDocuments
from mobe.core.domain.cells.interface import CELL_PATH_RULES
from mobe.core.domain.cells.runtime.layout import cell_path, owner_directory
from mobe.core.domain.cells.runtime.places import writer_directories
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _Node
from mobe.core.runtime.ports import StorageError
from tests.daemon.cells.runtime.cell_runtime_support import (
    ORG,
    runtime,
    write_as_older_release,
)
from tests.daemon.cells.runtime.exclusions.test_publication import Holder
from tests.daemon.cells.runtime.exclusions.test_publication import pub as pub
from tests.daemon.cells.runtime.holder.test_recovery import SECOND
from tests.daemon.cells.runtime.holder.test_rows import CID, SPEC
from tests.daemon.cells.runtime.holder.test_rows import world as world
from tests.daemon.orgfs.coordinator.support import OWNER, Cluster, Node, clone_node


@pytest.fixture
def replicas(tmp_path):
    owner = Node(OWNER, "origin", path_rules=CELL_PATH_RULES)
    nodes, runtimes = [owner], []
    try:
        sid = owner.fs.create_space(ORG).space_id
        owner.fs.mkdir(sid, "cells")
        owner.fs.mkdir(sid, "cells/agent")
        for name in ("first", "second", "third"):
            node = clone_node(owner, sid, OWNER, name, path_rules=CELL_PATH_RULES)
            nodes.append(node)
            rt, _ = runtime(
                tmp_path,
                node.fs,
                name=name,
                agent_holder=Holder(),
                documents=CellDocuments(node.fs, OWNER, monotonic=lambda: 1),
            )
            runtimes.append(rt)
        cluster = Cluster(sid, nodes)
        cluster.settle()
        yield sid, nodes, runtimes, cluster
    finally:
        for rt in runtimes:
            rt.close()
        for node in nodes:
            node.close()


def _copies(fs, sid):
    return {
        f"id:{r.node_id}": r.version
        for r in fs.listdir(sid, "id:root", recursive=True)
        if r.path == cell_path("agent", CID, OWNER)
        and r.kind == "doc"
        and not r.deleted
    }


def _duplicates(replicas, count=2):
    sid, nodes, runtimes, cluster = replicas
    nodes[0].fs.mkdir(sid, f"cells/agent/{owner_directory(OWNER)}")
    cluster.settle()
    for i, rt in enumerate(runtimes[:count]):
        rt.ensure(SPEC)
        for j in range(i):
            rt.update(CID, name=f"edit-{j}")
        rt.run_once()
        assert not rt.dirty()
    cluster.settle()
    fs = nodes[1].fs
    versions = _copies(fs, sid)
    assert len(versions) == count
    return sorted(versions, key=lambda ref: decode(fs.read_text(sid, ref)[0]).revision)


def _tend(rt):
    rt._agents.begin()
    rt._tend_documents()


@pytest.mark.parametrize(
    "change", ["moved", "unreadable", "return", "winner", "loser", "gone"]
)
def test_ranked_copies_rechecked_before_removal(replicas, monkeypatch, change):
    sid, nodes, runtimes, _ = replicas
    low, high = _duplicates(replicas)
    fs, rt = nodes[1].fs, runtimes[0]
    holder = rt._agents.registry
    read = fs.read_text
    calls, expected = [], []
    newer = replace(rt.lookup(CID), name="successor", revision=10)

    def handover(space, ref):
        result = read(space, ref)
        calls.append(ref)
        if len(calls) == 2:
            holder.held = None if change == "unreadable" else False
            if change in ("winner", "loser", "return"):
                target = high if change == "winner" else low
                fs.write_text(
                    sid,
                    target,
                    encode(newer),
                    expect_version=fs.stat(sid, target).version,
                )
            if change in ("return", "gone"):
                fs.remove(sid, high)
            if change not in ("moved", "unreadable"):
                holder.held = True
            expected.append(_copies(fs, sid))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(fs, "read_text", handover)
        _tend(rt)
    assert len(calls) == 2 and _copies(fs, sid) == expected[0]
    assert (CID, sid) in rt._agents.deferred
    holder.held = True
    _tend(rt)
    assert list(_copies(fs, sid)) == [
        low if change in ("return", "gone", "loser") else high
    ]


@pytest.mark.parametrize("change", ["lost", "winner-changed", "next-changed"])
def test_each_duplicate_removal_has_its_own_check(replicas, monkeypatch, change):
    sid, nodes, runtimes, _ = replicas
    low, middle, high = _duplicates(replicas, 3)
    fs, rt = nodes[1].fs, runtimes[0]
    versions = _copies(fs, sid)
    remove = fs.remove
    calls = []

    def interleave(space, ref, **kwargs):
        calls.append((ref, kwargs))
        remove(space, ref, **kwargs)
        if len(calls) == 1:
            if change == "lost":
                rt._agents.registry.held = False
            else:
                target = high if change == "winner-changed" else middle
                fs.write_text(
                    sid,
                    target,
                    encode(replace(rt.lookup(CID), revision=11)),
                    expect_version=versions[target],
                )

    monkeypatch.setattr(fs, "remove", interleave)
    _tend(rt)
    assert set(_copies(fs, sid)) == {middle, high}
    assert calls == [(low, {"expect_version": versions[low]})]
    assert (CID, sid) in rt._agents.deferred
    rt._agents.registry.held = True
    _tend(rt)
    assert calls == [(low, {"expect_version": versions[low]})]
    monkeypatch.setattr(rt._documents, "_monotonic", lambda: 6)
    _tend(rt)
    assert list(_copies(fs, sid)) == [middle if change == "next-changed" else high]


def test_loser_changes_at_the_conditional_remove(replicas, monkeypatch):
    sid, nodes, runtimes, _ = replicas
    low, high = _duplicates(replicas)
    fs, rt = nodes[1].fs, runtimes[0]
    remove = fs.remove
    newer = replace(rt.lookup(CID), revision=8)

    def swap(space, ref, **kw):
        rt._agents.registry.held = False
        fs.write_text(
            space, ref, encode(newer), expect_version=fs.stat(space, ref).version
        )
        rt._agents.registry.held = True
        remove(space, ref, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(fs, "remove", swap)
        _tend(rt)
    assert set(_copies(fs, sid)) == {low, high}
    assert decode(fs.read_text(sid, low)[0]) == newer
    _tend(rt)
    assert set(_copies(fs, sid)) == {low, high}
    monkeypatch.setattr(rt._documents, "_monotonic", lambda: 6)
    _tend(rt)
    assert list(_copies(fs, sid)) == [low]


def test_two_devices_remove_only_the_same_lower_ranked_version(replicas, monkeypatch):
    sid, nodes, runtimes, cluster = replicas
    low, high = _duplicates(replicas)
    before = _copies(nodes[1].fs, sid)
    barrier = Barrier(2, timeout=10)
    calls = []
    for node in nodes[1:3]:

        def together(space, ref, *, remove=node.fs.remove, **kw):
            calls.append((ref, kw.get("expect_version")))
            barrier.wait()
            return remove(space, ref, **kw)

        monkeypatch.setattr(node.fs, "remove", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(_tend, runtimes[:2]))
    cluster.settle()
    for node in nodes:
        assert _copies(node.fs, sid) == {high: before[high]}
        assert decode(node.fs.read_text(sid, high)[0]).revision == 2
    assert calls == [(low, before[low])] * 2


@pytest.mark.parametrize(
    "after", [False, None, True], ids=["moved", "unreadable", "held"]
)
@pytest.mark.parametrize("position", ["first", "spare"])
def test_tidy_checks_after_reading_authors(replicas, monkeypatch, after, position):
    sid, nodes, runtimes, cluster = replicas
    directory = f"cells/agent/{owner_directory(OWNER)}"
    for node in nodes[1:3]:
        node.fs.mkdir(sid, directory)
    cluster.settle()
    fs, rt = nodes[1].fs, runtimes[0]
    cell = rt.ensure(SPEC)
    first, spare = writer_directories(fs, sid, "agent", OWNER, OWNER)
    chosen = first if position == "first" else spare
    fs.write_text(sid, f"{chosen}/{CID}.json", encode(cell), create_only=True)
    rt._cache.mark_clean(CID, cell.revision)
    rt._dirty.clear()
    authors = fs.document_authors
    reads, changes = [], []

    def handover(*args):
        result = authors(*args)
        reads.append(args)
        rt._agents.registry.held = after
        return result

    monkeypatch.setattr(fs, "document_authors", handover)
    for method in ("move", "remove", "mkdir"):

        def record(*args, real=getattr(fs, method), name=method, **kw):
            changes.append((name, args[1], kw))
            return real(*args, **kw)

        monkeypatch.setattr(fs, method, record)
    version = fs.stat(sid, spare).version
    _tend(rt)
    assert reads
    if not after:
        assert not changes
    else:
        assert changes[-1] == ("remove", spare, {"expect_version": version})
        assert len(changes) == (1 if chosen == first else 2)


@pytest.mark.parametrize("after", [False, None], ids=["moved", "unreadable"])
@pytest.mark.parametrize("step", ["mkdir", "move", "after-move"])
def test_tidy_checks_each_directory_change(pub, monkeypatch, after, step):
    w = pub
    rt = w.open()
    w.seed(rt)
    fs, sid = w.fs, w.space
    nodes = fs._space(sid).nodes
    root = step == "mkdir"
    nodes["-first"] = _Node(
        node_id="-first",
        parent="root" if root else fs.stat(sid, "cells").node_id,
        name="cells" if root else "agent",
        kind="dir",
        version="1",
        modified_by=fs.author,
    )
    authors = fs.document_authors
    calls = []

    def handover(*args):
        result = authors(*args)
        if step != "after-move":
            w.policy.held = after
        return result

    monkeypatch.setattr(fs, "document_authors", handover)
    for method in ("move", "remove", "mkdir"):

        def record(*args, real=getattr(fs, method), name=method, **kwargs):
            calls.append(name)
            result = real(*args, **kwargs)
            w.policy.held = after
            return result

        monkeypatch.setattr(fs, method, record)
    _tend(rt)
    assert calls == (["move"] if step == "after-move" else [])
    assert w.policy.held is after


@pytest.mark.parametrize("occupied", [True, False])
def test_foreign_directory_at_document_path(pub, monkeypatch, occupied):
    w = pub
    rt = w.open()
    w.seed(rt)
    fs, sid = w.fs, w.space
    fs.remove(sid, w.path)
    fs.invite(sid, "user:other", "rw")
    with monkeypatch.context() as patch:
        patch.setattr(fs, "author", "user:other")
        patch.setattr(fs, "_path_rules", None)
        row = fs.mkdir(sid, w.path)
        if occupied:
            fs.write_text(sid, w.path + "/child", "preserve")
    remove = fs.remove
    calls = []

    def record(space, ref, **kw):
        calls.append((ref, kw))
        remove(space, ref, **kw)

    monkeypatch.setattr(fs, "remove", record)
    _tend(rt)
    if occupied:
        assert not calls
        assert fs.read_text(sid, w.path + "/child")[0] == "preserve"
        assert (CID, sid) in rt._agents.deferred
    else:
        assert calls == [(f"id:{row.node_id}", {"expect_version": row.version})]


@pytest.mark.parametrize("change", ["moved", "unreadable", "return", "held"])
def test_clear_checks_after_blank(pub, monkeypatch, change):
    w = pub
    rt, node = _foreign_document(w)
    cell = rt.lookup(CID)
    ref = f"id:{node.node_id}"
    write, remove = w.fs.write_text, w.fs.remove
    blanks, removals = [], []
    successor = encode(replace(cell, name="successor", revision=9))

    def blank(sid, node, content, **kw):
        result = write(sid, node, content, **kw)
        if node == ref and content == "{}":
            blanks.append(result.version)
            w.policy.held = None if change == "unreadable" else False
            if change == "return":
                write(sid, node, successor, expect_version=result.version)
            if change in ("return", "held"):
                w.policy.held = True
        return result

    def record(sid, node, **kw):
        removals.append((node, kw))
        return remove(sid, node, **kw)

    monkeypatch.setattr(w.fs, "write_text", blank)
    monkeypatch.setattr(w.fs, "remove", record)
    _tend(rt)
    assert len(blanks) == 1
    if change != "held":
        assert w.fs.read_text(w.space, ref)[0] == (
            successor if change == "return" else "{}"
        )
        assert (CID, w.space) in rt._agents.deferred
    if change in ("moved", "unreadable"):
        assert not removals
    else:
        assert removals == [(ref, {"expect_version": blanks[0]})]


@pytest.mark.parametrize("change", ["moved", "unreadable", "return", "held"])
def test_drop_old_checks_the_compared_version_and_last_holder(pub, monkeypatch, change):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    write_as_older_release(w.fs, w.space, w.old, encode(cell), w.fs.author)
    old = w.fs.stat(w.space, w.old)
    ref = f"id:{old.node_id}"
    updated = replace(cell, name="successor", revision=5)
    stat, due, remove = rt._mirror.stat, rt._documents._due, w.fs.remove
    swapped, removals = [], []

    def swap(*args):
        result = stat(*args)
        if not swapped and change == "return":
            w.policy.held = False
            w.fs.write_text(w.space, ref, encode(updated), expect_version=old.version)
            w.policy.held = True
            swapped.append(True)
        return result

    def handover(key):
        result = due(key)
        if key == (w.space, f"old:{CID}") and change in ("moved", "unreadable"):
            w.policy.held = None if change == "unreadable" else False
            swapped.append(True)
        return result

    def record(sid, node, **kwargs):
        removals.append((node, kwargs))
        return remove(sid, node, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(rt._mirror, "stat", swap)
        patch.setattr(rt._documents, "_due", handover)
        patch.setattr(w.fs, "remove", record)
        rt.run_once()
    if change != "held":
        assert swapped
        assert decode(w.fs.read_text(w.space, ref)[0]) == (
            updated if change == "return" else cell
        )
        w.policy.held = True
        if change == "return":
            rt.run_once()
            assert decode(w.fs.read_text(w.space, ref)[0]) == updated
            w.now += 5000
        rt.run_once()
        with pytest.raises(StorageError):
            w.fs.stat(w.space, ref)
    if change in ("moved", "unreadable"):
        assert not removals
    else:
        assert removals == [(ref, {"expect_version": old.version})]


def test_old_remove_error_does_not_abort_other_repairs(pub, monkeypatch):
    w = pub
    rt = w.open()
    cells = [rt.ensure(SPEC), rt.ensure(SECOND)]
    rt.run_once()
    for cell in cells:
        write_as_older_release(
            w.fs, w.space, cell_path("agent", cell.cell_id), encode(cell), w.fs.author
        )
    remove = w.fs.remove
    attempts = []

    def first_fails(sid, ref, **kw):
        attempts.append(ref)
        if len(attempts) == 1:
            raise OSError("unavailable")
        remove(sid, ref, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "remove", first_fails)
        rt.run_once()
    assert len(attempts) == 2
    assert w.fs.stat(w.space, attempts[0])
    with pytest.raises(StorageError):
        w.fs.stat(w.space, attempts[1])
    rt.run_once()
    assert w.fs.stat(w.space, attempts[0])
    w.now += 5000
    rt.run_once()
    with pytest.raises(StorageError):
        w.fs.stat(w.space, attempts[0])


def _foreign_document(w):
    rt = w.open()
    w.seed(rt)
    w.fs.invite(w.space, "user:other", "rw")
    write_as_older_release(
        w.fs,
        w.space,
        w.path,
        "foreign",
        "user:other",
        expect_version=w.fs.stat(w.space, w.path).version,
    )
    w.history.clear()
    w.log.events.clear()
    return rt, w.fs.stat(w.space, w.path)


def test_handover_before_blanking_does_not_delay_return(pub, monkeypatch):
    w = pub
    rt, node = _foreign_document(w)
    due = rt._documents._due

    def handover(key):
        ready = due(key)
        w.policy.held = False
        return ready

    with monkeypatch.context() as patch:
        patch.setattr(rt._documents, "_due", handover)
        _tend(rt)
    assert not w.history and w.fs.stat(w.space, w.path) == node
    assert (CID, w.space) in rt._agents.deferred
    w.policy.held = True
    rt.run_once()
    assert w.history[0][2] == "{}"
    assert w.read() == rt.lookup(CID)


@pytest.mark.parametrize(
    "change", ["held", "moved", "unreadable", "return", "unavailable"]
)
def test_failed_blank_checks_error_holder_and_original_version(
    pub, monkeypatch, change
):
    w = pub
    rt, node = _foreign_document(w)
    ref = f"id:{node.node_id}"
    write, remove = w.fs.write_text, w.fs.remove
    blanks, removals = [], []

    def reject(sid, target, content, **kw):
        blanks.append((target, content, kw))
        if change == "unavailable":
            raise StorageError("unavailable")
        if change != "held":
            w.policy.held = None if change == "unreadable" else False
        if change == "return":
            write(sid, target, "successor", expect_version=node.version)
            w.policy.held = True
        raise StorageError("invalid-argument")

    def record(sid, target, **kw):
        removals.append((target, kw))
        remove(sid, target, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "write_text", reject)
        patch.setattr(w.fs, "remove", record)
        _tend(rt)
    assert blanks == [(ref, "{}", {"expect_version": node.version})]
    if change in ("held", "return"):
        assert removals == [(ref, {"expect_version": node.version})]
    else:
        assert not removals
    if change == "held":
        with pytest.raises(StorageError):
            w.fs.stat(w.space, ref)
        return
    assert (CID, w.space) in rt._agents.deferred
    w.policy.held = True
    _tend(rt)
    assert w.fs.read_text(w.space, ref)[0] == (
        "successor" if change == "return" else "foreign"
    )
    assert not any(entry[2] == "{}" for entry in w.history)
    w.now += 5000
    rt.run_once()
    assert w.read() == rt.lookup(CID)


REPAIR_PASSES = [1, 2, 4, 8, 16, 32]


@pytest.mark.parametrize("fault", ["remove", "rewrite", "handover"])
def test_interrupted_blank_backs_off_over_50_passes(pub, monkeypatch, fault):
    w = pub
    rt, node = _foreign_document(w)
    write, remove = w.fs.write_text, w.fs.remove
    blanks, attempts = [], []

    def record(sid, ref, content, **kw):
        result = write(sid, ref, content, **kw)
        if w.fs.author != "user:other":
            blanks.append((step, content))
            if fault == "handover":
                w.policy.held = False
        return result

    def interrupt(sid, ref, **kw):
        attempts.append(step)
        if fault == "rewrite":
            write_as_older_release(
                w.fs,
                sid,
                w.path,
                f"edit-{step}",
                "user:other",
                expect_version=w.fs.stat(sid, ref).version,
            )
            return remove(sid, ref, **kw)
        raise StorageError("unavailable")

    monkeypatch.setattr(w.fs, "write_text", record)
    monkeypatch.setattr(w.fs, "remove", interrupt)
    for step in range(1, 51):
        w.now += 5000
        w.policy.held = True
        if fault == "rewrite":
            write_as_older_release(
                w.fs,
                w.space,
                w.path,
                f"peer-{step}",
                "user:other",
                expect_version=w.fs.stat(w.space, w.path).version,
            )
        rt.run_once()
        if fault == "rewrite" and step in REPAIR_PASSES:
            assert w.fs.read_text(w.space, f"id:{node.node_id}")[0] == f"edit-{step}"
    assert blanks == [(step, "{}") for step in REPAIR_PASSES]
    assert attempts == ([] if fault == "handover" else REPAIR_PASSES)
    assert not w.log.events
    monkeypatch.setattr(w.fs, "write_text", write)
    monkeypatch.setattr(w.fs, "remove", remove)
    w.now += 70000
    rt.run_once()
    assert w.read() == rt.lookup(CID)


def test_old_removal_backs_off_over_50_passes(pub, monkeypatch):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    write_as_older_release(w.fs, w.space, w.old, encode(cell), w.fs.author)
    attempts = []
    w.history.clear()
    w.log.events.clear()

    def unavailable(*args, **kwargs):
        attempts.append(step)
        raise StorageError("unavailable")

    monkeypatch.setattr(w.fs, "remove", unavailable)
    for step in range(1, 51):
        w.now += 5000
        rt.run_once()
    assert attempts == REPAIR_PASSES
    assert not w.history
    assert w.log.names() == ["cell.old_document_kept"] * len(REPAIR_PASSES)


@pytest.mark.parametrize("fault", ["decode", "read"])
def test_unreadable_duplicate_backs_off_over_50_passes(replicas, monkeypatch, fault):
    sid, nodes, runtimes, _ = replicas
    low, _ = _duplicates(replicas)
    fs, rt = nodes[1].fs, runtimes[0]
    if fault == "decode":
        fs.write_text(
            sid,
            low,
            '{"schema":"mobe-cell/v2"}',
            expect_version=fs.stat(sid, low).version,
        )
    read = fs.read_text
    reads, changes = [], []

    def record(space, ref):
        if ref == low:
            reads.append(step)
            if fault == "read":
                raise StorageError("unavailable")
        return read(space, ref)

    def unexpected(*args, **kw):
        changes.append(args)
        raise AssertionError("unreadable duplicate was changed")

    monkeypatch.setattr(rt._documents, "_monotonic", lambda: 1 + step * 5)
    monkeypatch.setattr(fs, "read_text", record)
    monkeypatch.setattr(fs, "remove", unexpected)
    monkeypatch.setattr(fs, "write_text", unexpected)
    rt._logger.events.clear()
    for step in range(1, 51):
        _tend(rt)
    assert reads == REPAIR_PASSES
    assert not changes
    assert rt._logger.names() == (
        ["cell.settle_failed"] * len(REPAIR_PASSES) if fault == "decode" else []
    )


@pytest.mark.parametrize("fault", ["document", "listing"])
def test_conflict_reread_only_listing_failure_blocks_other_edits(
    pub, monkeypatch, fault
):
    w = pub
    rt = w.open()
    bad, good = sorted(
        [rt.ensure(SPEC), rt.ensure(SECOND)], key=lambda cell: cell.cell_id
    )
    rt.run_once()
    path = cell_path("agent", bad.cell_id, w.fs.author)
    other = cell_path("agent", good.cell_id, w.fs.author)
    node = w.fs.stat(w.space, path)
    ref = f"id:{node.node_id}"
    w.fs.write_text(
        w.space, ref, encode(replace(bad, revision=5)), expect_version=node.version
    )
    rt.update(bad.cell_id, name="pending")
    read, listing, write = w.fs.read_text_snapshot, w.fs.listdir, w.fs.write_text
    failures = []
    stale = False

    def conflict(sid, target, *args, **kwargs):
        nonlocal stale
        try:
            return write(sid, target, *args, **kwargs)
        except StorageError as error:
            if error.code == "stale-write" and target == ref:
                stale = True
            raise

    def unavailable(sid, target, **kwargs):
        nonlocal stale
        if stale and (fault == "listing" or target == ref):
            stale = False
            failures.append(target)
            raise StorageError("unavailable")
        return (listing if fault == "listing" else read)(sid, target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "write_text", conflict)
        patch.setattr(
            w.fs, "listdir" if fault == "listing" else "read_text_snapshot", unavailable
        )
        for n in range(3):
            edit = rt.update(good.cell_id, name=f"edit-{n}")
            rt.run_once()
            assert len(failures) == n + 1
            assert (w.space in rt._agents.unreadable) == (fault == "listing")
            if fault == "document":
                assert decode(w.fs.read_text(w.space, other)[0]) == edit
                assert rt.dirty() == {bad.cell_id}
                assert (bad.cell_id, w.space) in rt._agents.deferred
            else:
                assert decode(w.fs.read_text(w.space, other)[0]) == good
    rt.run_once()
    assert decode(w.fs.read_text(w.space, other)[0]) == edit
    assert decode(w.fs.read_text(w.space, path)[0]).name == "pending"
