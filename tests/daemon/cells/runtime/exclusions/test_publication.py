"""Publication through the pass boundary with a mutable holder and isolated storage."""

from contextlib import contextmanager
from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import CellBinding
from mobe.core.domain.cells.runtime.layout import cell_path
from mobe.core.domain.cells.runtime.mirror import RemoteCopy
from mobe.core.runtime.ports import StorageError
from mobe.identity import org_space_name
from mobe.kernel import subject_cell_id
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.holder.test_rows import AID, CID, SPEC, PowerLoss
from tests.daemon.cells.runtime.holder.test_rows import world as world


class Holder:
    def __init__(self):
        self.held = True
        self.excluded = set()
        self.reads = []
        self.blocked = False
        self.locked = False

    def __call__(self, aid):
        return self.held

    def carried(self, aid):
        return self.blocked

    def exclusion_snapshot(self):
        return {AID: set(self.excluded_spaces(AID))}

    def agent_for_cell(self, cid):
        return AID if cid == CID else None

    def excluded_spaces(self, aid):
        self.reads.append(aid)
        if self.excluded is None:
            raise OSError("exclusions unavailable")
        return frozenset(self.excluded)

    @contextmanager
    def guard(self):
        self.locked = True
        try:
            yield
        finally:
            self.locked = False


def absent(w, path=None):
    with pytest.raises(StorageError) as error:
        w.fs.stat(w.space, path or w.path)
    assert error.value.code in ("unknown-doc", "not-found")


@pytest.fixture
def pub(world, monkeypatch):
    w = world
    w.policy = Holder()
    w.open = lambda: w.start(holder=w.policy, repair=True)
    w.history = []
    real = w.fs.write_text

    def record(sid, node, content, **kwargs):
        w.history.append((sid, node, content, kwargs, w.policy.locked))
        return real(sid, node, content, **kwargs)

    monkeypatch.setattr(w.fs, "write_text", record)
    return w


def test_unreadable_exclusion_never_adopts_or_writes(pub):
    w = pub
    c = w.seed(w.start("peer"))
    w.policy.excluded = None
    rt = w.open()
    rt.run_once()
    assert rt.lookup(CID) is None and not w.cache.copies(CID)
    rt.ensure(SPEC)
    rt.update(CID, name="mine")
    w.history.clear()
    rt.run_once()
    assert not w.history and CID in rt.dirty() and w.read() == c
    w.policy.excluded = set()
    rt.run_once()
    assert w.read().name == "mine"


def interrupted(w, rt, monkeypatch):
    w.policy.excluded.add(w.space)
    w.history.clear()
    with monkeypatch.context() as patch:
        patch.setattr(
            w.fs, "remove", lambda *a, **kw: (_ for _ in ()).throw(PowerLoss())
        )
        with pytest.raises(PowerLoss):
            rt.run_once()
    assert w.fs.read_text(w.space, w.path)[0] == "{}"
    assert w.cache.pending_withdrawal(CID, w.space)
    rt.close()


def test_non_holder_is_read_only_under_exclusion_and_pending_withdrawal(
    pub, monkeypatch
):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    interrupted(w, rt, monkeypatch)
    w.policy.held = False
    w.policy.reads.clear()
    new = replace(c, revision=5, name="new")
    w.put(new)
    w.history.clear()
    reader = w.open()
    reader.run_once()
    assert reader.lookup(CID) == new and not w.policy.reads and not w.history
    assert w.cache.pending_withdrawal(CID, w.space)


def test_pending_withdrawal_finishes_after_restart(pub, monkeypatch):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    interrupted(w, rt, monkeypatch)
    rt = w.open()
    w.policy.excluded = None
    rt.run_once()
    assert w.cache.pending_withdrawal(CID, w.space) and w.cache.copies(CID)
    assert "cell.document_rejected" not in w.log.names()
    w.policy.excluded = {w.space}
    rt.run_once()
    absent(w)
    assert rt.lookup(CID) == c and not w.cache.pending_withdrawal(CID, w.space)
    assert not w.cache.copies(CID) and [x[2] for x in w.history] == ["{}"]


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("old", [True, False])
def test_excluded_copy_never_becomes_local_in_both_scan_orders(
    pub, monkeypatch, reverse, old
):
    w = pub
    second = w.fs.create_space(org_space_name("group-other")).space_id
    c = w.seed(w.start("source"))
    unwanted = replace(c, name="excluded", revision=9)
    if old:
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.old, encode(unwanted), w.fs.author)
    else:
        w.put(unwanted)
    w.policy.excluded.add(w.space)
    w.history.clear()
    rt = w.open()
    spaces = sorted(
        rt._read_spaces(), key=lambda s: s.space_id == second, reverse=reverse
    )
    monkeypatch.setattr(rt, "_read_spaces", lambda: tuple(spaces))
    rt.run_once()
    assert rt.lookup(CID) == w.read(second) == c
    absent(w, w.old if old else w.path)
    assert [x[2] for x in w.history] == ["{}"] and not w.warnings()


def test_excluded_empty_space_is_a_noop(pub):
    w = pub
    w.policy.excluded.add(w.space)
    rt = w.open()
    rt.ensure(SPEC)
    w.cache.set_copy(CID, w.space, "gone", "stale")
    for _ in range(3):
        rt.run_once()
    assert not w.history and not rt.dirty() and not w.cache.copies(CID)


def test_f6_cancel_exclusion_after_interrupted_withdrawal_restores_document(
    pub, monkeypatch
):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    interrupted(w, rt, monkeypatch)
    w.policy.excluded.clear()
    rt = w.open()
    rt.run_once()
    absent(w)
    assert not w.cache.pending_withdrawal(CID, w.space)
    assert CID in rt.dirty() and [x[2] for x in w.history] == ["{}"]
    rt.run_once()
    assert w.read() == c and not rt.dirty()


def test_active_current_copy_delegates_to_holder_rules(pub):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    w.put(replace(c, revision=4, name="other"))
    w.policy.reads.clear()
    w.history.clear()
    rt.run_once()
    assert w.policy.reads and not w.history[-1][-1]
    assert w.read() == replace(c, revision=5) and w.warnings() == 1


def test_active_space_recreates_after_exclusion_cancel(pub):
    w = pub
    w.policy.excluded.add(w.space)
    rt = w.open()
    c = w.seed(rt)
    absent(w)
    w.policy.excluded.clear()
    rt.run_once()
    rt.run_once()
    assert w.read() == c and not rt.dirty()


def test_old_layout_holder_preserves_local_cell_and_removes_old_copy(pub):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    write_as_older_release(
        w.fs, w.space, w.old, encode(replace(c, name="legacy")), w.fs.author
    )
    w.policy.reads.clear()
    rt.run_once()
    absent(w, w.old)
    assert w.policy.reads and rt.lookup(CID) == w.read() == c


def test_landing_carried_exclusions_blocks_runtime_flush(pub):
    w = pub
    rt = w.open()
    rt.ensure(SPEC)
    w.policy.blocked = True
    rt.run_once()
    assert not w.history and CID in rt.dirty() and not w.policy.reads
    w.policy.blocked = False
    rt.run_once()
    assert w.read() == rt.lookup(CID)


def damage(w, rt):
    c = w.seed(rt)
    w.fs.invite(w.space, "user:other", "rw")
    w.fs.remove(w.space, w.path)
    write_as_older_release(w.fs, w.space, w.path, "{}", "user:other")
    w.history.clear()
    w.policy.reads.clear()
    return c


def test_active_unverified_owner_document_is_repaired(pub):
    w = pub
    rt = w.open()
    c = damage(w, rt)
    rt.run_once()
    assert w.policy.reads and w.read() == c and not rt.dirty()


def test_excluded_unverified_document_is_left_alone(pub):
    w = pub
    rt = w.open()
    c = damage(w, rt)
    w.policy.excluded.add(w.space)
    rt.run_once()
    assert w.fs.read_text(w.space, w.path)[0] == "{}" and not w.history
    assert rt.lookup(CID) == c


@pytest.mark.parametrize("document", ["foreign", "newer", "verified"])
@pytest.mark.parametrize("cached", [True, False])
def test_excluded_document_never_blocks_active_edit(pub, document, cached):
    w = pub
    active = w.fs.create_space(org_space_name("group-active")).space_id
    rt = w.open()
    if document == "foreign":
        damage(w, rt)
    else:
        w.seed(rt)
        if document == "newer":
            w.fs.write_text(w.space, w.path, '{"schema":"mobe-cell/v2"}')
    if not cached:
        w.cache.drop_copy(CID, w.space)
    w.policy.excluded.add(w.space)
    before = w.fs.read_text(w.space, w.path)
    edit = rt.update(CID, name="for active space")
    w.history.clear()
    rt.run_once()
    assert w.read(active) == edit
    if document == "verified":
        absent(w)
    else:
        assert w.fs.read_text(w.space, w.path) == before
        assert all(entry[0] == active for entry in w.history)
    assert not rt.dirty() and not w.cache.load()[CID][1]
    rt.close()
    assert not w.open().dirty()


def test_pending_excluded_pair_keeps_edit_open(pub, monkeypatch):
    w = pub
    active = w.fs.create_space(org_space_name("group-active")).space_id
    rt = w.open()
    w.seed(rt)
    interrupted(w, rt, monkeypatch)
    rt = w.open()
    edit = rt.update(CID, name="while pending")
    with monkeypatch.context() as patch:
        patch.setattr(
            w.fs,
            "remove",
            lambda *a, **kw: (_ for _ in ()).throw(StorageError("unavailable")),
        )
        rt.run_once()
    assert w.read(active) == edit and w.cache.pending_withdrawal(CID, w.space)
    assert CID in rt.dirty() and w.cache.load()[CID][1]
    rt.run_once()
    rt.run_once()
    assert not rt.dirty() and not w.cache.withdrawals()


def test_unreadable_space_is_retried_under_exclusion(pub, monkeypatch):
    w = pub
    second = w.fs.create_space(org_space_name("group-second")).space_id
    rt = w.open()
    c = w.seed(rt)
    w.policy.excluded.add(w.space)
    edit = rt.update(CID, name="changed")
    listing = w.fs.listdir

    def fail(sid, *args, **kwargs):
        if sid == w.space:
            raise OSError("offline")
        return listing(sid, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "listdir", fail)
        rt.run_once()
    assert w.read() == c and w.read(second) == edit and CID in rt.dirty()
    rt.run_once()
    absent(w)


def test_new_exclusion_between_metadata_check_and_first_create(pub, monkeypatch):
    w = pub
    rt = w.open()
    rt.ensure(SPEC)
    stat = rt._mirror.stat

    def change(*args):
        result = stat(*args)
        w.policy.excluded.add(w.space)
        return result

    monkeypatch.setattr(rt._mirror, "stat", change)
    rt.run_once()
    assert not w.history


def test_new_exclusion_before_immediate_correction(pub, monkeypatch):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    w.put(replace(c, revision=3, name="different"))
    commit = rt._commit_local

    def exclude(cell):
        commit(cell)
        w.policy.excluded.add(w.space)

    w.history.clear()
    monkeypatch.setattr(rt, "_commit_local", exclude)
    rt.run_once()
    assert all(row[2] == "{}" for row in w.history)
    rt.run_once()
    absent(w)


def test_a9_behind_kicks_after_persisting_dirty(pub, monkeypatch):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    rt.update(CID, name="intermediate")
    rt.update(CID, name=c.name)
    rt.run_once()
    w.put(c)
    kicked = []
    monkeypatch.setattr(rt, "kick", lambda: kicked.append(w.cache.load()[CID][1]))
    rt.run_once()
    assert kicked == [True]


def test_tend_oserror_leaves_healthy_space_writable(pub, monkeypatch):
    w = pub
    other = w.fs.create_space(org_space_name("group-healthy")).space_id
    rt = w.open()
    before = w.seed(rt)
    edit = rt.update(CID, name="updated")
    tend = rt._documents.tend

    def fail(sid, *args):
        if sid == w.space:
            raise OSError("offline")
        return tend(sid, *args)

    monkeypatch.setattr(rt._documents, "tend", fail)
    rt.run_once()
    assert w.read() == before and w.read(other) == edit


def test_unknown_registry_leaves_pending_node_intact(pub, monkeypatch):
    w = pub
    rt = w.open()
    w.seed(rt)
    interrupted(w, rt, monkeypatch)
    w.policy.held = None
    w.policy.reads.clear()
    rt = w.open()
    rt.run_once()
    assert not w.policy.reads and w.cache.pending_withdrawal(CID, w.space)
    assert w.fs.read_text(w.space, w.path)[0] == "{}"


def test_one_failed_snapshot_does_not_hide_another_agent(pub, monkeypatch):
    w = pub
    source = w.start("source")
    c = w.seed(source)
    other = w.seed(source, replace(SPEC, binding=CellBinding.subject("a.worker0002")))
    node = w.fs.stat(w.space, w.path)
    read = w.fs.read_text_snapshot

    def fail_one(sid, path):
        if path == f"id:{node.node_id}":
            raise OSError("one document offline")
        return read(sid, path)

    rt = w.open()
    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "read_text_snapshot", fail_one)
        rt.run_once()
    assert rt.lookup(CID) is None and rt.lookup(other.cell_id) == other
    rt.run_once()
    assert rt.lookup(CID) == c


def test_exclusion_error_at_end_keeps_cancellation_pending(pub, monkeypatch):
    w = pub
    rt = w.open()
    w.seed(rt)
    interrupted(w, rt, monkeypatch)
    w.policy.excluded.clear()
    rt = w.open()
    drop = w.cache.drop_copy

    def lose_settings(*args):
        drop(*args)
        w.policy.excluded = None

    with monkeypatch.context() as patch:
        patch.setattr(w.cache, "drop_copy", lose_settings)
        rt.run_once()
    assert w.cache.pending_withdrawal(CID, w.space)
    w.policy.excluded = set()
    rt.run_once()
    absent(w)
    rt.run_once()
    assert w.read() == rt.lookup(CID)


@pytest.mark.parametrize("settings_error", [False, True])
def test_failed_stat_prevents_withdrawal_or_write_for_this_pass(
    pub, monkeypatch, settings_error
):
    w = pub
    rt = w.open()
    c = w.seed(rt)
    rt.update(CID, name="next")
    w.history.clear()
    if not settings_error:
        w.policy.excluded.add(w.space)
    read = w.policy.excluded_spaces

    def fail(*args):
        if settings_error:

            def once(aid):
                monkeypatch.setattr(rt._agents.publication, "exclusions", read)
                raise OSError("settings unavailable")

            patch.setattr(rt._agents.publication, "exclusions", once)
        raise OSError("directory unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(rt._mirror, "stat", fail)
        rt.run_once()
    assert not w.history and w.read() == c and CID in rt.dirty()
    rt.run_once()
    if settings_error:
        assert w.read().name == "next"
    else:
        absent(w)


def test_carried_warning_once_per_cell_until_unblocked(pub):
    w = pub
    rt = w.open()
    rt.ensure(SPEC)
    w.policy.blocked = True
    for _ in range(4):
        rt.run_once()
    event = (
        "warn",
        "cell.agent_landing_pending",
        {"cell": CID, "reason": "carried-exclusions"},
    )
    assert [item for item in w.log.events if item[1] == event[1]] == [event]
    assert not w.history and CID in rt.dirty()
    w.policy.blocked = False
    rt.run_once()
    w.policy.blocked = True
    rt.run_once()
    assert [item for item in w.log.events if item[1] == event[1]] == [event, event]


def test_settings_warning_and_recovery_once_for_shared_store(pub):
    w = pub
    rt = w.open()
    rt.ensure(SPEC)
    rt.ensure(replace(SPEC, binding=CellBinding.subject("a.worker0002")))
    for _ in range(2):
        w.policy.excluded = None
        for _ in range(4):
            rt.run_once()
        w.policy.excluded = set()
        for _ in range(3):
            rt.run_once()
    events = [
        (level, name)
        for level, name, _ in w.log.events
        if name.startswith("cell.agent_exclusions_")
    ]
    assert (
        events
        == [
            ("warn", "cell.agent_exclusions_failed"),
            ("info", "cell.agent_exclusions_recovered"),
        ]
        * 2
    )


@pytest.mark.parametrize(
    "operation", ["adopt", "adopt_old", "correct", "drop_old", "repair"]
)
@pytest.mark.parametrize("change", ["exclude", "unreadable", "carried"])
def test_live_before_action(pub, monkeypatch, operation, change):
    w = pub
    rt = w.open()
    if operation == "repair":
        cell = damage(w, rt)
    else:
        cell = w.seed(w.start("peer") if operation.startswith("adopt") else rt)
    if operation.endswith("old"):
        if operation == "adopt_old":
            w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.old, encode(cell), w.fs.author)
    if operation == "correct":
        w.put(replace(cell, name="changed", revision=8))
    w.history.clear()
    snapshot = w.policy.exclusion_snapshot
    seen = []

    def stale():
        seen.append(True)
        value = snapshot()
        if change == "carried":
            w.policy.blocked = True
        elif change == "exclude":
            w.policy.excluded.add(w.space)
        else:
            w.policy.excluded = None
        return value

    monkeypatch.setattr(rt._agents.publication, "snapshot", stale)
    rt.run_once()
    assert seen == [True]
    assert rt.lookup(CID) == (None if operation.startswith("adopt") else cell)
    assert not w.warnings() and not rt._agents.wait.active((CID, w.space))
    if operation == "repair":
        assert w.fs.read_text(w.space, w.path)[0] == "{}" and not w.history
    if operation.endswith("old") and not w.history:
        assert w.fs.stat(w.space, w.old)
    if change != "exclude":
        assert not w.history
    assert all(entry[2] == "{}" for entry in w.history)


def test_store_reads_outside_lock(pub, monkeypatch):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    w.put(replace(cell, name="changed"))
    seen = []

    def spy(fn):
        def check(*args):
            seen.append(rt._lock._is_owned())
            return fn(*args)

        return check

    policy = rt._agents.publication
    for name in ("carried", "snapshot", "exclusions"):
        monkeypatch.setattr(policy, name, spy(getattr(policy, name)))
    rt.run_once()
    assert seen and not any(seen)


@pytest.mark.parametrize("step", ["tend", "settle", "scan", "old_scan"])
def test_unexpected_error_isolated_and_logged(pub, monkeypatch, step):
    w = pub
    rt = w.open()
    c = w.seed(rt)

    def fail(*args, **kwargs):
        raise TypeError("secret payload")

    if step == "tend":
        monkeypatch.setattr(rt._documents, "tend", fail)
    elif step == "settle":
        rt._documents._settled.clear()
        monkeypatch.setattr(w.fs, "document_authors", fail)
    else:
        if step == "old_scan":
            write_as_older_release(w.fs, w.space, w.old, encode(c), w.fs.author)
        else:
            w.put(replace(c, revision=9))
        monkeypatch.setattr(rt._mirror, "_read_node", fail)
    w.log.events.clear()
    rt.run_once()
    assert "secret payload" not in str(w.log.events)
    assert any(
        fields.get("errorType") == "TypeError"
        and fields.get("space") == w.space
        and (step == "tend" or fields.get("cell") == CID)
        for _, _, fields in w.log.events
    )
    assert rt.lookup(CID) == c


@pytest.mark.parametrize("old", [False, True])
def test_changed_membership_cannot_promote_a_read_only_row(pub, monkeypatch, old):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    space = rt._read_spaces()[0]
    node = w.fs.stat(w.space, w.path)
    incoming = replace(cell, name="peer edit", revision=cell.revision + 1)
    found = RemoteCopy(incoming, w.space, node.node_id, str(node.version), old)
    rt._agents.begin()
    calls = []

    def joining(aid, *, live=False):
        calls.append((live, rt._lock._is_owned()))
        return len(calls) > 2

    monkeypatch.setattr(rt._agents, "_lookup", joining)
    w.history.clear()
    assert not rt._agents.observe(space, found)
    assert len(calls) == 3 and calls[-1] == (True, True)
    assert rt.lookup(CID) is cell and not w.history and not w.warnings()


@pytest.mark.parametrize("body", ["valid", "blank"])
def test_seen_rejection_does_not_hide_later_old_withdrawal(pub, body):
    w = pub
    cell = w.seed(w.start("peer"))
    w.fs.remove(w.space, w.path)
    write_as_older_release(w.fs, w.space, w.old, "not a cell", w.fs.author)
    old = w.fs.stat(w.space, w.old)
    rt = w.open()
    rt.run_once()
    assert rt._seen.get((w.space, old.node_id)) == str(old.version)
    text = encode(cell) if body == "valid" else "{}"
    w.fs.write_text(w.space, f"id:{old.node_id}", text, expect_version=old.version)
    w.policy.excluded.add(w.space)
    w.history.clear()
    rt.run_once()
    absent(w, w.old)
    assert rt.lookup(CID) is None
    assert [entry[2] for entry in w.history] == (["{}"] if body == "valid" else [])


def test_later_exclusion_still_withdraws_unchanged_valid_old_copy(pub):
    w = pub
    cell = w.seed(w.start("peer"))
    w.fs.remove(w.space, w.path)
    write_as_older_release(w.fs, w.space, w.old, encode(cell), w.fs.author)
    w.policy.held = False
    rt = w.open()
    rt.run_once()
    assert rt.lookup(CID) == cell and w.fs.stat(w.space, w.old)
    w.policy.held = True
    w.policy.excluded.add(w.space)
    rt.run_once()
    absent(w, w.old)


def test_vanished_written_copy_uses_one_stat_for_flush(pub, monkeypatch):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    w.fs.remove(w.space, w.path)
    stat = rt._mirror.stat
    calls = []

    def count(*args):
        calls.append(args)
        return stat(*args)

    monkeypatch.setattr(rt._mirror, "stat", count)
    space = rt._read_spaces()[0]
    assert not rt._agents.flush(space, cell, rt._pass_bindings.get)
    assert len(calls) == 1
    assert not w.cache.copies(CID)


@pytest.mark.parametrize(
    "fault", ["ORGFS_CONTENT_PENDING", "oserror", "unknown-doc", "not-found"]
)
def test_old_read_failure_only_defers_affected_pair(pub, monkeypatch, fault):
    w = pub
    rt = w.open()
    cells = [
        rt.ensure(SPEC),
        rt.ensure(replace(SPEC, binding=CellBinding.subject("a.worker0002"))),
    ]
    bad, good = sorted(cells, key=lambda cell: cell.cell_id)
    old = cell_path("agent", bad.cell_id)
    write_as_older_release(w.fs, w.space, old, "{}", w.fs.author)
    node = w.fs.stat(w.space, old)
    read = w.fs.read_text_snapshot
    gone = fault in ("unknown-doc", "not-found")

    def fault_one(sid, path):
        if path == f"id:{node.node_id}":
            if gone:
                w.fs.remove(sid, path)
            if fault == "oserror":
                raise OSError("unreadable")
            raise StorageError(fault)
        return read(sid, path)

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "read_text_snapshot", fault_one)
        rt.run_once()
    assert w.space not in rt._agents.unreadable
    assert w.fs.stat(w.space, cell_path("agent", good.cell_id, w.fs.author))
    assert rt.dirty() == (set() if gone else {bad.cell_id})
    assert ((bad.cell_id, w.space) in rt._agents.deferred) is not gone
    if not gone:
        absent(w, cell_path("agent", bad.cell_id, w.fs.author))
    for _ in range(2):
        rt.run_once()
    assert not rt.dirty()
    assert w.fs.stat(w.space, cell_path("agent", bad.cell_id, w.fs.author))


@pytest.mark.parametrize("blank", [True, False])
def test_old_document_vanished_at_author_check(pub, monkeypatch, blank):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    body = "{}" if blank else encode(cell)
    write_as_older_release(w.fs, w.space, w.old, body, w.fs.author)
    node = w.fs.stat(w.space, w.old)
    authors = w.fs.document_authors
    removed = []

    def disappear(sid, path):
        if path == f"id:{node.node_id}":
            w.fs.remove(sid, path)
            removed.append(path)
        return authors(sid, path)

    monkeypatch.setattr(w.fs, "document_authors", disappear)
    rt.run_once()
    assert removed == [f"id:{node.node_id}"]
    assert (CID, w.space) not in rt._agents.deferred
    assert "cell.scan_failed" not in w.log.names()
    assert w.read() == cell


class PairHolder(Holder):
    def __init__(self, subjects):
        super().__init__()
        self.subjects = subjects
        self.retired = None
        self.spaces = {}

    def __call__(self, aid):
        return aid != self.retired

    def exclusion_snapshot(self):
        return self.spaces.copy()

    def excluded_spaces(self, aid):
        return self.spaces.get(aid, set())

    def agent_for_cell(self, cid):
        return self.subjects.get(cid)


def _retiring_first(w, layout, orphan=False):
    subjects = {subject_cell_id("agent", aid): aid for aid in (AID, "a.worker02")}
    first, second = sorted(subjects)
    w.policy = PairHolder(subjects)
    rt = w.open()
    cell = rt.ensure(replace(SPEC, binding=CellBinding.subject(subjects[first])))
    if not orphan:
        rt.ensure(replace(SPEC, binding=CellBinding.subject(subjects[second])))
    rt.run_once()
    assert not rt.dirty()
    path = cell_path("agent", first, w.fs.author)
    if layout == "old":
        w.fs.remove(w.space, path)
        path = cell_path("agent", first)
        write_as_older_release(w.fs, w.space, path, encode(cell), w.fs.author)
    rt.retire(first)
    w.policy.retired = subjects[first]
    w.policy.spaces[subjects[first]] = {w.space}
    return rt, first, second, path


@contextmanager
def _retirement_fault(w, monkeypatch, path, fault):
    node = w.fs.stat(w.space, path)
    read, listing = w.fs.read_text_snapshot, w.fs.listdir
    hits = []
    calls = 0

    def fail_read(sid, ref):
        if ref == f"id:{node.node_id}":
            hits.append(ref)
            if fault == "oserror":
                raise OSError("offline")
            raise StorageError("content_pending")
        return read(sid, ref)

    def change_listing(sid, ref, **kwargs):
        nonlocal calls
        rows = listing(sid, ref, **kwargs)
        if kwargs.get("recursive") and any(r.node_id == node.node_id for r in rows):
            calls += 1
            if fault == "first" or calls % 2 == 0:
                hits.append(ref)
                if fault == "changed":
                    return tuple(r for r in rows if r.node_id != node.node_id)
                raise StorageError("content_pending")
        return rows

    with monkeypatch.context() as patch:
        if fault in ("read", "oserror"):
            patch.setattr(w.fs, "read_text_snapshot", fail_read)
        else:
            patch.setattr(w.fs, "listdir", change_listing)
        yield
    assert len(hits) >= 3


@pytest.mark.parametrize("layout", ["current", "old"])
@pytest.mark.parametrize("fault", ["read", "oserror", "changed"])
@pytest.mark.parametrize("operation", ["edit", "adopt", "repair", "withdraw", "blank"])
def test_retirement_isolates_document_fault(pub, monkeypatch, layout, fault, operation):
    w = pub
    rt, first, second, path = _retiring_first(w, layout, operation == "blank")
    other = cell_path("agent", second, w.fs.author)
    with _retirement_fault(w, monkeypatch, path, fault):
        for _ in range(2):
            rt.run_once()
            assert first in rt.dirty() and w.fs.stat(w.space, path)
        expected = rt.lookup(second)
        if operation == "edit":
            expected = rt.update(second, name="published")
        elif operation == "adopt":
            expected = replace(expected, revision=expected.revision + 3)
            node = w.fs.stat(w.space, other)
            w.fs.write_text(
                w.space, other, encode(expected), expect_version=node.version
            )
        elif operation == "repair":
            w.now += 6000
            w.fs.remove(w.space, other)
        elif operation == "withdraw":
            w.policy.spaces[expected.binding.value] = {w.space}
        else:
            assert expected is None and not w.cache.withdrawals()
            blank = cell_path("agent", second) if layout == "old" else other
            write_as_older_release(w.fs, w.space, blank, "{}", w.fs.author)
        rt.run_once()
        if operation in ("withdraw", "blank"):
            absent(w, blank if operation == "blank" else other)
            assert not w.cache.withdrawals() and not w.cache.copies(second)
        else:
            assert (
                rt.lookup(second)
                == decode(w.fs.read_text(w.space, other)[0])
                == expected
            )
        assert rt.dirty() == {first} and w.fs.stat(w.space, path)
        assert (first, w.space) in rt._agents.deferred
        assert w.space not in rt._agents.unreadable
        warnings = [
            fields
            for level, _, fields in w.log.events
            if level == "warn"
            and fields.get("cell") == first
            and fields.get("space") == w.space
        ]
        assert len(warnings) == 1
    rt.run_once()
    absent(w, path)
    rt.run_once()
    assert not rt.dirty() and not w.cache.withdrawals() and not w.cache.copies(first)


@pytest.mark.parametrize("layout", ["current", "old"])
@pytest.mark.parametrize("fault", ["first", "second"])
def test_retirement_listing_failure_blocks_space(pub, monkeypatch, layout, fault):
    w = pub
    rt, first, second, path = _retiring_first(w, layout)
    other = cell_path("agent", second, w.fs.author)
    original = rt.lookup(second)
    edit = rt.update(second, name="pending")
    with _retirement_fault(w, monkeypatch, path, fault):
        for _ in range(3):
            rt.run_once()
            assert w.space in rt._agents.unreadable and rt.dirty() == {first, second}
            assert decode(w.fs.read_text(w.space, other)[0]) == original
            assert w.fs.stat(w.space, path)
    rt.run_once()
    absent(w, path)
    assert decode(w.fs.read_text(w.space, other)[0]) == edit
    rt.run_once()
    assert not rt.dirty()


@pytest.mark.parametrize("layout", ["current", "old"])
def test_retirement_isolates_one_failed_live_exclusion(pub, monkeypatch, layout):
    w = pub
    rt, first, second, path = _retiring_first(w, layout)
    other = cell_path("agent", second, w.fs.author)
    calls = []

    def lookup(aid):
        if aid == w.policy.retired:
            calls.append(aid)
            raise OSError("one Agent unavailable")
        return w.policy.excluded_spaces(aid)

    with monkeypatch.context() as patch:
        patch.setattr(rt._agents.publication, "exclusions", lookup)
        for i in range(3):
            edit = rt.update(second, name=f"edit-{i}")
            rt.run_once()
            assert decode(w.fs.read_text(w.space, other)[0]) == edit
            assert rt.dirty() == {first} and w.fs.stat(w.space, path)
    assert len(calls) == 3
    assert w.log.names().count("cell.agent_exclusions_failed") == 1
    assert "cell.agent_exclusions_recovered" not in w.log.names()
    rt.run_once()
    absent(w, path)
    rt.run_once()
    assert not rt.dirty()
    assert w.log.names().count("cell.agent_exclusions_recovered") == 1


def test_another_writers_old_blank_is_silent(pub):
    w = pub
    rt = w.open()
    w.seed(rt)
    w.fs.invite(w.space, "user:other", "rw")
    write_as_older_release(w.fs, w.space, w.old, "{}", "user:other")
    w.history.clear()
    rt.run_once()
    assert not w.history and w.fs.read_text(w.space, w.old)[0] == "{}"
    assert "cell.document_rejected" not in w.log.names()
