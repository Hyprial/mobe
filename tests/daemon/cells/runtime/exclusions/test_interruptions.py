"""Reopen SQLite after each durable effect and inspect every storage write."""

from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.model import CellBinding
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _Node
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from tests.daemon.cells.runtime.cell_runtime_support import ORG, write_as_older_release
from tests.daemon.cells.runtime.holder.test_rows import CID, SPEC, PowerLoss
from tests.daemon.cells.runtime.holder.test_rows import world as world

from .test_publication import absent, interrupted
from .test_publication import pub as pub


@pytest.mark.parametrize("fault", ["current-blank", "old-blank", "unchanged"])
def test_one_failed_agent_lookup_does_not_stop_adoption(pub, monkeypatch, fault):
    w = pub
    rt = w.open()
    if fault == "unchanged":
        w.seed(rt)
    peer = w.start("peer")
    other = w.seed(peer, replace(SPEC, binding=CellBinding.subject("a.worker02")))
    calls = []

    def fail_one(cid):
        calls.append(cid)
        raise OSError("one Agent unavailable")

    with monkeypatch.context() as patch:
        if fault == "unchanged":
            patch.setattr(
                rt._agents, "unchanged", lambda cell, sid: fail_one(cell.cell_id)
            )
        else:
            path = w.old if fault == "old-blank" else w.path
            write_as_older_release(w.fs, w.space, path, "{}", w.fs.author)
            patch.setattr(w.policy, "agent_for_cell", fail_one)
        rt.run_once()
        assert calls == [CID]
        assert rt.lookup(other.cell_id) == other
        assert (CID, w.space) in rt._agents.deferred
        assert w.space not in rt._agents.unreadable
        if fault != "unchanged":
            assert w.fs.read_text(w.space, path)[0] == "{}"
    rt.run_once()
    if fault != "unchanged":
        absent(w, path)
    else:
        assert (CID, w.space) not in rt._agents.deferred


STEPS = [
    "begin_withdrawal",
    "write_text",
    "advance_withdrawal",
    "remove",
    "drop_copy",
    "clear_withdrawal",
]


@pytest.mark.parametrize("old", [True, False])
@pytest.mark.parametrize("stop", STEPS)
def test_withdrawal_restart_at_each_commit(pub, monkeypatch, stop, old):
    w = pub
    c = w.seed(w.start("peer"))
    if old:
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.old, encode(c), w.fs.author)
    w.policy.excluded.add(w.space)
    w.history.clear()
    rt = w.open()
    events = []
    with monkeypatch.context() as patch:

        def watch(name):
            obj = w.fs if name in ("write_text", "remove") else w.cache
            method = getattr(obj, name)

            def invoke(*args, **kwargs):
                if obj is w.fs:
                    assert args[1].startswith("id:") and kwargs["expect_version"]
                result = method(*args, **kwargs)
                events.append(name)
                if name == stop:
                    raise PowerLoss
                return result

            patch.setattr(obj, name, invoke)

        for name in STEPS:
            watch(name)
        with pytest.raises(PowerLoss):
            rt.run_once()
    assert events == STEPS[: STEPS.index(stop) + 1]
    rt.close()
    rt = w.open()
    assert bool(w.cache.pending_withdrawal(CID, w.space)) == (
        stop != "clear_withdrawal"
    )
    for _ in range(3):
        rt.run_once()
    absent(w, w.old if old else w.path)
    assert not w.cache.pending_withdrawal(CID, w.space) and not w.cache.copies(CID)
    assert rt.lookup(CID) is None and [x[2] for x in w.history] == ["{}"]


@pytest.mark.parametrize(
    "stop",
    [
        "include",
        "remove",
        "drop_copy",
        "clear_withdrawal",
        "put",
        "write_text",
        "set_copy",
        "mark_clean",
    ],
)
def test_cancel_and_reopen_at_every_commit(pub, monkeypatch, stop):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    interrupted(w, rt, monkeypatch)
    w.policy.excluded.clear()
    rt = w.open()
    if stop != "include":
        owner = w.fs if stop in ("remove", "write_text") else w.cache
        real = getattr(owner, stop)

        def crash(*args, **kwargs):
            real(*args, **kwargs)
            raise PowerLoss

        with monkeypatch.context() as patch:
            patch.setattr(owner, stop, crash)
            with pytest.raises(PowerLoss):
                rt.run_once()
                absent(w)
                rt.run_once()
    rt.close()
    rt = w.open()
    for _ in range(4):
        rt.run_once()
    assert rt.lookup(CID) == w.read() == c and not rt.dirty()
    assert not w.cache.pending_withdrawal(CID, w.space)
    writes = [x[2] for x in w.history]
    assert writes[0] == "{}" and writes[1:] in ([encode(c)], [encode(c), encode(c)])
    assert len(writes) == 2 or stop == "set_copy"


@pytest.mark.parametrize("old", [False, True])
def test_cancel_before_first_blank_preserves_live_version(pub, monkeypatch, old):
    w = pub
    cell = w.seed(w.start("peer"))
    path = w.old if old else w.path
    if old:
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, path, encode(cell), w.fs.author)
    before = w.fs.read_text(w.space, path)
    w.policy.excluded.add(w.space)
    rt = w.open()
    with monkeypatch.context() as patch:
        patch.setattr(
            w.fs, "write_text", lambda *a, **kw: (_ for _ in ()).throw(PowerLoss())
        )
        with pytest.raises(PowerLoss):
            rt.run_once()
    assert w.cache.pending_withdrawal(CID, w.space)
    rt.close()
    rt = w.open()
    w.policy.excluded.clear()
    w.history.clear()
    rt.run_once()
    assert not w.history and not w.cache.withdrawals()
    assert w.fs.read_text(w.space, path) == before and rt.lookup(CID) is None
    rt.run_once()
    assert rt.lookup(CID) == cell


def test_peer_replaces_active_blank_before_conditional_remove(pub, monkeypatch):
    w = pub
    cell = w.seed(w.start("peer"))
    w.fs.write_text(w.space, w.path, "{}")
    edit = replace(cell, name="peer edit", revision=9)
    remove = w.fs.remove

    def race(sid, node, **kwargs):
        w.fs.write_text(
            sid, node, encode(edit), expect_version=kwargs["expect_version"]
        )
        return remove(sid, node, **kwargs)

    rt = w.open()
    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "remove", race)
        rt.run_once()
    assert w.cache.pending_withdrawal(CID, w.space) and w.read() == edit
    w.history.clear()
    rt.run_once()
    assert not w.history and not w.cache.withdrawals() and rt.lookup(CID) is None
    rt.run_once()
    assert rt.lookup(CID) == w.read() == edit


@pytest.mark.parametrize("excluded", [True, False])
def test_pending_replaced_by_unknown_schema_releases_without_writing(
    pub, monkeypatch, excluded
):
    w = pub
    rt = w.open()
    w.seed(rt)
    interrupted(w, rt, monkeypatch)
    if not excluded:
        w.policy.excluded.clear()
    w.fs.write_text(w.space, w.path, '{"schema":"mobe-cell/v2"}')
    before = w.fs.read_text(w.space, w.path)
    w.history.clear()
    rt = w.open()
    for _ in range(3):
        rt.run_once()
    assert not w.cache.withdrawals() and not w.history
    assert w.fs.read_text(w.space, w.path) == before
    assert "cell.withdrawal_failed" not in w.log.names()


@pytest.mark.parametrize("change", ["active", "unknown", "pending", "excluded"])
def test_resume_decides_on_one_verified_version_and_live_policy(
    pub, monkeypatch, change
):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    interrupted(w, rt, monkeypatch)
    w.put(replace(cell, revision=8, name="new live version"))
    before = w.fs.read_text(w.space, w.path)
    w.history.clear()
    rt = w.open()
    read = w.fs.read_text_snapshot
    reads = []

    def on_read(sid, node):
        reads.append(node)
        if change == "pending":
            raise StorageError("ORGFS_CONTENT_PENDING")
        if change == "active":
            w.policy.excluded.clear()
        if change == "unknown":
            w.policy.excluded = None
        return read(sid, node)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "read_text_snapshot", on_read)
        patch.setattr(rt, "_read_spaces", lambda: None)
        rt.run_once()
    assert len(reads) == 1
    assert bool(w.cache.withdrawals()) == (change in ("pending", "unknown"))
    if change == "excluded":
        absent(w)
        assert [entry[2] for entry in w.history] == ["{}"]
    else:
        assert not w.history and w.fs.read_text(w.space, w.path) == before


def test_stale_delete_preserves_changed_node_until_reverified(pub, monkeypatch):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    w.policy.excluded.add(w.space)
    remove = w.fs.remove
    other = replace(c, revision=8, name="changed")
    seen = []

    def race(sid, path, **kwargs):
        assert path.startswith("id:") and not kwargs.get("permanent")
        w.fs.write_text(
            sid, path, encode(other), expect_version=kwargs["expect_version"]
        )
        with pytest.raises(StorageError) as stale:
            remove(sid, path, **kwargs)
        seen.append(stale.value.code)
        raise stale.value

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "remove", race)
        rt.run_once()
    assert seen == ["stale-write"] and w.read() == other
    assert w.cache.pending_withdrawal(CID, w.space) and w.cache.copies(CID)
    rt.run_once()
    absent(w)
    assert rt.lookup(CID) == c


def test_f6b_interrupted_old_layout_withdrawal_completes_on_later_pass(
    pub, monkeypatch
):
    w = pub
    c = w.seed(w.start("origin"))
    write_as_older_release(w.fs, w.space, w.old, encode(c), w.fs.author)
    w.history.clear()
    w.policy.excluded.add(w.space)
    rt = w.open()
    remove = w.fs.remove
    old = w.fs.stat(w.space, w.old)

    def fail(sid, path, **kwargs):
        if path == f"id:{old.node_id}":
            raise StorageError("unavailable")
        remove(sid, path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "remove", fail)
        for _ in range(3):
            rt.run_once()
        assert w.fs.read_text(w.space, w.old)[0] == "{}"
    rt.close()
    rt = w.open()
    rt.run_once()
    absent(w)
    absent(w, w.old)
    assert rt.lookup(CID) is None and [x[2] for x in w.history] == ["{}", "{}"]


def test_leaving_during_withdrawal_only_blocks_that_space_on_rejoin(pub, monkeypatch):
    w = pub
    other = w.fs.create_space(org_space_name("group-other")).space_id
    rt = w.open()
    w.seed(rt)
    w.policy.excluded.add(w.space)
    w.history.clear()

    def offline(*args, **kwargs):
        raise StorageError("unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "remove", offline)
        rt.run_once()
    pending = w.cache.pending_withdrawal(CID, w.space)
    assert pending and w.fs.read_text(w.space, w.path)[0] == "{}"
    spaces = w.fs.spaces
    with monkeypatch.context() as patch:
        patch.setattr(
            w.fs, "spaces", lambda: tuple(s for s in spaces() if s.space_id != w.space)
        )
        edit = rt.update(CID, name="changed while away")
        for _ in range(6):
            rt.run_once()
        assert (
            w.read(other) == edit
            and w.cache.pending_withdrawal(CID, w.space) == pending
        )
        assert not rt.dirty() and not w.cache.load()[CID][1]
        rt.close()
        rt = w.open()
        assert not rt.dirty() and w.cache.pending_withdrawal(CID, w.space) == pending
    w.policy.excluded.clear()
    rt.run_once()
    absent(w)
    assert not w.cache.pending_withdrawal(CID, w.space) and CID in rt.dirty()
    assert [body for sid, _, body, *_ in w.history if sid == w.space] == ["{}"]
    rt.run_once()
    assert w.read() == w.read(other) == edit and not rt.dirty()


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize("local", [False, True])
def test_orphan_blank_journal_before_conditional_remove(
    pub, monkeypatch, old, excluded, local
):
    w = pub
    w.seed(w.start("peer"))
    path = w.old if old else w.path
    if old:
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, path, "{}", w.fs.author)
    else:
        w.fs.write_text(w.space, path, "{}")
    blank = w.fs.stat(w.space, path)
    if excluded:
        w.policy.excluded.add(w.space)
    rt = w.open()
    if local:
        cell = rt.ensure(SPEC)
    w.history.clear()
    attempts = []

    def stop(sid, node, **kw):
        attempts.append((sid, node, kw, w.cache.pending_withdrawal(CID, sid)))
        raise StorageError("transport-error")

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "remove", stop)
        rt.run_once()
    assert attempts == [
        (
            w.space,
            f"id:{blank.node_id}",
            {"expect_version": blank.version},
            (blank.node_id, blank.version),
        )
    ]
    assert not w.history
    rt.close()
    rt = w.open()
    rt.run_once()
    absent(w, path)
    assert not w.history and not w.cache.pending_withdrawal(CID, w.space)
    rt.run_once()
    assert not rt.dirty()
    if local and not excluded:
        assert w.read() == cell
    else:
        absent(w)
        assert not w.history


@pytest.mark.parametrize("old", [False, True])
def test_non_holder_ignores_orphan_blank(pub, old):
    w = pub
    w.seed(w.start("peer"))
    if old:
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.old, "{}", w.fs.author)
    else:
        w.fs.write_text(w.space, w.path, "{}")
    w.policy.held = False
    rt = w.open()
    w.history.clear()
    rt.run_once()
    assert not w.history and not w.cache.withdrawals() and not w.policy.reads
    assert w.fs.read_text(w.space, w.old if old else w.path)[0] == "{}"


@pytest.mark.parametrize("change", ["author", "move", "layout", "transport-error"])
def test_pending_ownership_rechecked_before_removal(pub, monkeypatch, change):
    w = pub
    rt = w.open()
    w.seed(rt)
    interrupted(w, rt, monkeypatch)
    rt = w.open()
    node, version = w.cache.pending_withdrawal(CID, w.space)
    path = f"id:{node}"
    if change == "move":
        w.fs.mkdir(w.space, "archive")
        w.fs.move(w.space, path, "archive/moved.json")
    elif change == "layout":
        w.fs.move(w.space, path, w.old)
    elif change == "author":
        w.fs.invite(w.space, "user:other", "rw")
        write_as_older_release(w.fs, w.space, path, "other", "user:other")
    before = w.fs.read_text(w.space, path)
    w.history.clear()
    w.policy.excluded.clear()
    edit = rt.update(CID, name="new")
    steps = []
    clear = w.cache.clear_withdrawal

    def record(cid, sid):
        steps.append((w.cache.copies(cid), w.cache.pending_withdrawal(cid, sid)))
        clear(cid, sid)

    def offline(*args, **kwargs):
        raise StorageError("transport-error")

    with monkeypatch.context() as patch:
        patch.setattr(w.cache, "clear_withdrawal", record)
        if change == "transport-error":
            patch.setattr(w.fs, "read_text_snapshot", offline)
        rt.run_once()
    assert not w.history and w.fs.read_text(w.space, path) == before
    if change == "transport-error":
        assert not steps and w.cache.pending_withdrawal(CID, w.space) == (node, version)
    else:
        assert steps == [({}, (node, version))] and not w.cache.withdrawals()
    for _ in range(3):
        rt.run_once()
    assert w.read() == edit and not rt.dirty()
    if change == "move":
        assert w.fs.read_text(w.space, path) == before


@pytest.mark.parametrize("resume", [False, True])
def test_move_during_verification_preserves_node(pub, monkeypatch, resume):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    if resume:
        interrupted(w, rt, monkeypatch)
        rt = w.open()
        w.put(replace(cell, revision=8))
    w.policy.excluded.add(w.space)
    w.fs.mkdir(w.space, "archive")
    node = f"id:{w.fs.stat(w.space, w.path).node_id}"
    text = w.fs.read_text(w.space, node)[0]
    real = rt._mirror._read_node
    moved = []

    def move_before_verification(*args, **kwargs):
        if not moved:
            moved.append(w.fs.move(w.space, node, "archive/moved.json"))
        return real(*args, **kwargs)

    w.history.clear()
    monkeypatch.setattr(rt._mirror, "_read_node", move_before_verification)
    rt.run_once()
    assert moved and not w.history
    rt.run_once()
    assert w.fs.read_text(w.space, node)[0] == text
    assert not w.cache.pending_withdrawal(CID, w.space)


def test_orphan_blank_outside_organization_targets_is_untouched(pub, monkeypatch):
    w = pub
    rt = w.open()
    w.seed(rt)
    w.fs.write_text(w.space, w.path, "{}")
    monkeypatch.setattr(rt._spaces, "write_spaces", lambda *args: ())
    rt.run_once()
    assert w.fs.read_text(w.space, w.path)[0] == "{}" and not w.cache.withdrawals()


def _retiring(w, layout="current"):
    """A retired cell not written yet, with its copy in a space excluded since."""
    rt = w.open()
    cell = w.seed(rt)
    if layout == "old":
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.old, encode(cell), w.fs.author)
    gone = rt.retire(CID)
    w.policy.held = False
    w.policy.excluded.add(w.space)
    w.history.clear()
    return rt, gone


def _written_only_after_withdrawal(w, rt, path):
    for _ in range(3):
        rt.run_once()
        if CID not in rt.dirty():
            absent(w, path)
    absent(w, path)
    assert not rt.dirty() and not w.cache.withdrawals() and not w.cache.copies(CID)
    assert [x[2] for x in w.history] == ["{}"]


@pytest.mark.parametrize("layout", ["current", "old"])
@pytest.mark.parametrize(
    "code", ["content_pending", "ORGFS_CONTENT_PENDING", "unknown-space"]
)
def test_retirement_waits_for_unreadable_excluded_copy(pub, monkeypatch, layout, code):
    w = pub
    rt, gone = _retiring(w, layout)
    path = w.old if layout == "old" else w.path
    node = w.fs.stat(w.space, path)
    reads = []

    def unavailable(sid, ref):
        reads.append((sid, ref))
        raise StorageError(code)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "read_text_snapshot", unavailable)
        for _ in range(2):
            reads.clear()
            rt.run_once()
            assert (w.space, f"id:{node.node_id}") in reads
            assert CID in rt.dirty() and w.cache.load()[CID] == (gone, True)
            assert not w.history and not w.cache.withdrawals()
            assert w.fs.stat(w.space, path).version == node.version
    _written_only_after_withdrawal(w, rt, path)
    assert w.cache.load()[CID] == (gone, False)


@pytest.mark.parametrize("layout", ["current", "old"])
@pytest.mark.parametrize("code", ["unknown-doc", "not-found"])
def test_retirement_retries_excluded_copy_that_vanished_after_listing(
    pub, monkeypatch, layout, code
):
    w = pub
    rt, gone = _retiring(w, layout)
    path = w.old if layout == "old" else w.path
    node = w.fs.stat(w.space, path)
    removed = []

    def vanish(sid, ref):
        w.fs.remove(sid, ref, expect_version=node.version)
        removed.append((sid, ref))
        raise StorageError(code)

    monkeypatch.setattr(w.fs, "read_text_snapshot", vanish)
    rt.run_once()
    assert removed == [(w.space, f"id:{node.node_id}")]
    absent(w, path)
    assert CID in rt.dirty() and w.cache.load()[CID] == (gone, True)
    rt.run_once()
    assert not rt.dirty() and w.cache.load()[CID] == (gone, False)
    assert not w.history and not w.cache.withdrawals()


@pytest.mark.parametrize("layout", ["current", "old"])
@pytest.mark.parametrize("change", ["replace", "move"])
def test_retirement_retries_a_changed_node_before_read(
    pub, monkeypatch, layout, change
):
    w = pub
    rt, gone = _retiring(w, layout)
    path, other = (w.old, w.path) if layout == "old" else (w.path, w.old)
    node = w.fs.stat(w.space, path)
    read = w.fs.read_text_snapshot
    changed = []

    def race(sid, ref):
        if not changed and ref == f"id:{node.node_id}":
            changed.append(ref)
            if change == "replace":
                w.fs.remove(sid, ref, expect_version=node.version)
                live = replace(gone, name="replacement", retired=False, revision=3)
                write_as_older_release(w.fs, sid, path, encode(live), w.fs.author)
                w.history.clear()
            else:
                w.fs.move(sid, ref, other)
        return read(sid, ref)

    monkeypatch.setattr(w.fs, "read_text_snapshot", race)
    rt.run_once()
    assert changed and CID in rt.dirty() and w.cache.load()[CID] == (gone, True)
    target = path if change == "replace" else other
    assert (w.fs.stat(w.space, target).node_id == node.node_id) is (change == "move")
    assert not w.history and not w.cache.withdrawals()
    _written_only_after_withdrawal(w, rt, target)
    absent(w, other if change == "replace" else path)


@pytest.mark.parametrize("layout", ["current", "old"])
def test_retirement_cannot_miss_a_move_while_listing_layouts(pub, monkeypatch, layout):
    w = pub
    rt, gone = _retiring(w, layout)
    source, target = (w.old, w.path) if layout == "old" else (w.path, w.old)
    node = w.fs.stat(w.space, source)
    writer = w.fs.stat(w.space, w.path.rpartition("/")[0])
    listing = w.fs.listdir
    documents = rt._mirror.documents
    moved = []

    def move_after_listing(sid, ref, **kwargs):
        rows = listing(sid, ref, **kwargs)
        if not moved and (ref == f"id:{writer.node_id}" or kwargs.get("recursive")):
            moved.append(w.fs.move(sid, f"id:{node.node_id}", target).path)
        return rows

    def during_flush(*args):
        with monkeypatch.context() as patch:
            patch.setattr(w.fs, "listdir", move_after_listing)
            return documents(*args)

    monkeypatch.setattr(rt._mirror, "documents", during_flush)
    rt.run_once()
    assert moved == [target] and CID in rt.dirty() and not w.history
    _written_only_after_withdrawal(w, rt, target)
    assert w.cache.load()[CID] == (gone, False)


@pytest.mark.parametrize("when", ["before", "after"])
def test_retirement_rechecks_a_rejected_version_that_changed(pub, monkeypatch, when):
    w = pub
    rt, gone = _retiring(w)
    live = w.fs.read_text(w.space, w.path)[0]
    node = w.fs.write_text(w.space, w.path, '{"schema":"mobe-cell/v2"}')
    read = w.fs.read_text_snapshot
    changed = []

    def race(sid, ref):
        if changed or ref != f"id:{node.node_id}":
            return read(sid, ref)
        previous = read(sid, ref) if when == "after" else None
        changed.append(w.fs.write_text(sid, ref, live, expect_version=node.version))
        w.history.clear()
        return previous or read(sid, ref)

    monkeypatch.setattr(w.fs, "read_text_snapshot", race)
    rt.run_once()
    assert changed and CID in rt.dirty() and not w.history
    assert w.fs.stat(w.space, w.path).version == changed[0].version
    _written_only_after_withdrawal(w, rt, w.path)
    assert w.cache.load()[CID] == (gone, False)


def test_retirement_rechecks_an_empty_directory_after_a_move_to_a_duplicate(
    pub, monkeypatch
):
    w = pub
    rt, gone = _retiring(w)
    parent = w.fs.stat(w.space, "cells")
    agent = w.fs.stat(w.space, "cells/agent")
    node = w.fs.stat(w.space, w.path)
    listing = w.fs.listdir
    moved = []

    def move_to_duplicate(sid, ref, **kwargs):
        if not moved and ref == f"id:{agent.node_id}" and kwargs.get("recursive"):
            w.fs._space(sid).nodes["second"] = _Node(
                node_id="second",
                parent=parent.node_id,
                name="agent",
                kind="dir",
                version="1",
                modified_by=w.fs.author,
            )
            moved.append(w.fs.move(sid, f"id:{node.node_id}", "id:second").path)
        return listing(sid, ref, **kwargs)

    monkeypatch.setattr(w.fs, "listdir", move_to_duplicate)
    rt.run_once()
    assert moved == [w.old] and CID in rt.dirty() and not w.history
    _written_only_after_withdrawal(w, rt, f"id:{node.node_id}")
    assert w.cache.load()[CID] == (gone, False)


@pytest.mark.parametrize("place", ["duplicate", "foreign"])
def test_retirement_finishes_with_a_stable_misplaced_document(pub, place):
    w = pub
    rt, gone = _retiring(w)
    w.fs.remove(w.space, w.path)
    if place == "duplicate":
        parent = w.fs.stat(w.space, "cells/agent")
        w.fs._space(w.space).nodes["duplicate"] = _Node(
            node_id="duplicate",
            parent=parent.node_id,
            name=w.path.split("/")[-2],
            kind="dir",
            version="1",
            modified_by=w.fs.author,
        )
        ref = f"id:duplicate/{CID}.json"
        w.fs.write_text(w.space, ref, '{"schema":"mobe-cell/v2"}', create_only=True)
    else:
        ref = f"cells/agent/other/{CID}.json"
        write_as_older_release(w.fs, w.space, ref, encode(gone), w.fs.author)
    node = w.fs.stat(w.space, ref)
    w.history.clear()
    rt.run_once()
    assert not rt.dirty() and w.cache.load()[CID] == (gone, False)
    assert w.fs.stat(w.space, ref).version == node.version
    assert not w.history and not w.cache.withdrawals()


def test_retirement_stops_retrying_unknown_space_after_leaving(pub, monkeypatch):
    w = pub
    other = w.fs.create_space(org_space_name("group-other")).space_id
    rt, gone = _retiring(w)
    read = w.fs.read_text_snapshot
    attempts = []

    def unavailable(sid, ref):
        if sid == w.space:
            attempts.append(ref)
            raise StorageError("unknown-space")
        return read(sid, ref)

    monkeypatch.setattr(w.fs, "read_text_snapshot", unavailable)
    rt.run_once()
    assert attempts and CID in rt.dirty()
    attempts.clear()
    monkeypatch.setattr(rt._spaces, "_left_orgs", lambda: {ORG})
    rt.run_once()
    assert [s.space_id for s in rt._agents.write_spaces(gone.scope)] == [other]
    assert not attempts and w.read(other) == gone
    assert not rt.dirty() and w.cache.load()[CID] == (gone, False)


@pytest.mark.parametrize("layout", ["current", "old"])
@pytest.mark.parametrize("registered", [False, True])
def test_retired_cell_withdraws_its_excluded_copy_before_it_is_written(
    pub, layout, registered
):
    w = pub
    rt, gone = _retiring(w, layout)
    w.policy.held = registered
    _written_only_after_withdrawal(w, rt, w.old if layout == "old" else w.path)
    assert rt.lookup(CID) == gone


@pytest.mark.parametrize(
    "stop",
    ["start", *STEPS],
)
def test_retired_cell_finishes_its_excluded_withdrawal_after_restart(
    pub, monkeypatch, stop
):
    w = pub
    rt, gone = _retiring(w)
    if stop != "start":
        owner = w.fs if stop in ("write_text", "remove") else w.cache
        real = getattr(owner, stop)

        def crash(*args, **kwargs):
            real(*args, **kwargs)
            raise PowerLoss

        with monkeypatch.context() as patch:
            patch.setattr(owner, stop, crash)
            with pytest.raises(PowerLoss):
                rt.run_once()
    assert w.cache.load()[CID] == (gone, True)
    rt.close()
    rt = w.open()
    _written_only_after_withdrawal(w, rt, w.path)
    assert rt.lookup(CID) == gone


@pytest.mark.parametrize("document", ["foreign", "unknown"])
@pytest.mark.parametrize("restart", [False, True])
def test_retired_cell_leaves_an_unverified_excluded_document_and_is_written(
    pub, document, restart
):
    w = pub
    rt, gone = _retiring(w)
    if document == "foreign":
        w.fs.invite(w.space, "user:other", "rw")
        write_as_older_release(
            w.fs,
            w.space,
            w.path,
            encode(replace(gone, name="other")),
            "user:other",
            expect_version=w.fs.stat(w.space, w.path).version,
        )
    else:
        w.fs.write_text(w.space, w.path, '{"schema":"mobe-cell/v2"}')
    before = w.fs.read_text(w.space, w.path)[0], w.fs.stat(w.space, w.path).version
    w.history.clear()
    if restart:
        rt.close()
        rt = w.open()
    for _ in range(2):
        rt.run_once()
    assert not rt.dirty() and rt.lookup(CID) == gone and not w.cache.withdrawals()
    assert not w.history
    assert before == (
        w.fs.read_text(w.space, w.path)[0],
        w.fs.stat(w.space, w.path).version,
    )
