"""Membership and exclusions can change between publication and a local or remote write."""

from dataclasses import replace

import pytest

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.runtime.holder.publication import Row
from mobe.core.domain.cells.runtime.mirror import RemoteCopy
from tests.daemon.cells.runtime.cell_runtime_support import write_as_older_release
from tests.daemon.cells.runtime.holder.test_rows import AID, CID, SPEC, PowerLoss
from tests.daemon.cells.runtime.holder.test_rows import world as world

from .test_publication import absent
from .test_publication import pub as pub


@pytest.mark.parametrize("stop", [False, True])
def test_exclusion_during_write_withdraws_without_acknowledging(pub, monkeypatch, stop):
    w = pub
    rt = w.open()
    rt.ensure(SPEC)
    write = w.fs.write_text
    held = []

    def race(sid, path, content, **kwargs):
        held.append((rt._lock._is_owned(), w.policy.locked))
        assert sid not in w.policy.excluded or content == "{}"
        result = write(sid, path, content, **kwargs)
        if content != "{}":
            w.policy.excluded.add(sid)
            if stop:
                raise PowerLoss
        return result

    monkeypatch.setattr(w.fs, "write_text", race)
    if stop:
        with pytest.raises(PowerLoss):
            rt.run_once()
        assert not w.cache.copies(CID) and CID in rt.dirty()
        rt.close()
        rt = w.open()
    else:
        monkeypatch.setattr(rt, "_read_spaces", lambda: None)
    rt.run_once()
    absent(w)
    assert not w.cache.copies(CID) and not rt._agents.written
    assert held == [(False, False), (False, False)]
    assert len(w.history) == 2 and w.history[-1][2] == "{}"


def test_exclusion_during_directory_creation_stops_full_write(pub, monkeypatch):
    w = pub
    rt = w.open()
    rt.ensure(SPEC)
    mkdir = w.fs.mkdir

    def change(sid, *args, **kwargs):
        result = mkdir(sid, *args, **kwargs)
        w.policy.excluded.add(sid)
        return result

    monkeypatch.setattr(w.fs, "mkdir", change)
    rt.run_once()
    assert w.space in w.policy.excluded and not w.history


def _remote(w, cell, old, retired):
    peer = replace(cell, name="peer", revision=5, retired=retired)
    if old:
        w.fs.remove(w.space, w.path)
        write_as_older_release(w.fs, w.space, w.old, encode(peer), w.fs.author)
    else:
        w.put(peer)
    w.history.clear()
    node = w.fs.stat(w.space, w.old if old else w.path)
    return RemoteCopy(peer, w.space, node.node_id, str(node.version), old)


@pytest.mark.parametrize("old", [False, True], ids=["current", "old"])
@pytest.mark.parametrize("retired", [False, True], ids=["live", "retired"])
@pytest.mark.parametrize("excluded", [False, True], ids=["active", "excluded"])
@pytest.mark.parametrize("joining", [True, False], ids=["join", "leave"])
def test_membership_changes_after_publication_row(
    pub, monkeypatch, old, retired, excluded, joining
):
    w = pub
    source = w.open() if not joining else w.start("peer")
    cell = w.seed(source)
    found = _remote(w, cell, old, retired)
    rt = w.open() if joining else source
    w.policy.held = not joining
    if excluded:
        w.policy.excluded.add(w.space)
    before = w.cache.copies(CID)
    publication = rt._agents.publication
    row = publication.row
    observed = []
    expected = Row.B2 if joining else Row.B4 if excluded else Row.B9 if old else Row.B7

    def change(*args, **kwargs):
        result = row(*args, **kwargs)
        if result is expected and (joining or excluded or kwargs.get("live")):
            observed.append(result)
            w.policy.held = joining
            if joining:
                rt.ensure(SPEC)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(publication, "row", change)
        if joining:
            rt.run_once()
        else:
            rt._agents.begin()
            assert not rt._agents.observe(rt._read_spaces()[0], found)
    assert observed == [expected]
    assert rt.lookup(CID) == cell and (CID in rt.dirty()) is joining
    assert w.cache.load()[CID] == (cell, joining)
    assert w.cache.copies(CID) == before and (w.space, found.node_id) not in rt._seen
    assert not w.history and not w.warnings() and not w.cache.withdrawals()
    assert w.fs.stat(w.space, w.old if old else w.path).version == found.version
    rt.run_once()
    if not joining:
        assert rt.lookup(CID) == found.cell and not w.history
    elif excluded:
        absent(w, w.old if old else w.path)
        assert [entry[2] for entry in w.history] == ["{}"]
        assert rt.lookup(CID) == cell
    else:
        assert w.read() == rt.lookup(CID) and w.read().name == cell.name
        assert not w.read().retired and not rt.dirty()
        if old:
            absent(w, w.old)
        else:
            assert w.read().revision > found.cell.revision


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize(
    "held,after", [(False, None), (True, None), (True, False), (False, True)]
)
def test_first_adoption_requires_unchanged_membership(
    pub, monkeypatch, old, held, after
):
    w = pub
    found = _remote(w, w.seed(w.start("peer")), old, False)
    rt = w.open()
    w.policy.held = held
    row = rt._agents.publication.row
    changed = []

    def change(*args, **kwargs):
        result = row(*args, **kwargs)
        if not changed and (not held or kwargs.get("live")):
            changed.append(result)
            w.policy.held = after
        return result

    monkeypatch.setattr(rt._agents.publication, "row", change)
    rt.run_once()
    assert changed and rt.lookup(CID) is None and not w.cache.load()
    assert not w.cache.copies(CID) and (w.space, found.node_id) not in rt._seen
    assert not w.history


@pytest.mark.parametrize("after", [False, None])
def test_old_adoption_rechecks_membership_after_stat(pub, monkeypatch, after):
    w = pub
    found = _remote(w, w.seed(w.start("peer")), True, False)
    rt = w.open()
    stat = rt._mirror.stat
    checked = []

    def change(*args):
        result = stat(*args)
        checked.append(result)
        w.policy.held = after
        return result

    monkeypatch.setattr(rt._mirror, "stat", change)
    rt._agents.begin()
    assert not rt._agents.observe(rt._read_spaces()[0], found)
    assert checked == [None] and rt.lookup(CID) is None and not w.cache.load()
    assert not w.history and not w.cache.copies(CID)


@pytest.mark.parametrize("after", [False, None])
def test_missing_rechecks_membership_after_listing(pub, monkeypatch, after):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    before = w.cache.copies(CID)
    written = rt._agents.written.copy()
    w.fs.remove(w.space, w.path)
    stat = rt._mirror.stat
    checked = []

    def change(*args):
        result = stat(*args)
        checked.append(result)
        w.policy.held = after
        return result

    monkeypatch.setattr(rt._mirror, "stat", change)
    rt._agents.begin()
    rt._agents.check_missing(cell, rt._read_spaces()[0])
    assert checked == [None] and not rt.dirty() and w.cache.load()[CID] == (cell, False)
    assert w.cache.copies(CID) == before and rt._agents.written == written


def test_membership_lost_during_last_old_layout_policy_check(pub, monkeypatch):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    write_as_older_release(w.fs, w.space, w.old, encode(cell), w.fs.author)
    before = w.fs.stat(w.space, w.old)
    w.history.clear()
    publication = rt._agents.publication
    exclusions = publication.exclusions
    checks = []

    def leave(aid):
        result = exclusions(aid)
        checks.append(rt._lock._is_owned())
        if len(checks) == 2:
            w.policy.held = False
        return result

    monkeypatch.setattr(publication, "exclusions", leave)
    rt.run_once()
    assert checks == [False, False]
    assert w.fs.stat(w.space, w.old).version == before.version
    assert not w.history and not rt.dirty()


HANDOVERS = ["published", "adopted", "unreadable", "held"]


def _publish(w, how, cell):
    """The device that took the Agent writes its own version into the known node."""
    if how == "published":
        w.put(replace(cell, name="successor", revision=cell.revision + 3))


def _state(w):
    node = w.fs.stat(w.space, w.path)
    return w.fs.read_text(w.space, w.path)[0], node.version, w.cache.load().get(CID)


def _leave(w, how):
    """The registry stops confirming this device; return what the next holder relies on."""
    w.policy.held = {"unreadable": None, "held": True}.get(how, False)
    w.history.clear()
    return _state(w)


def _removes(w, monkeypatch):
    calls = []
    remove = w.fs.remove

    def record(*args, **kwargs):
        calls.append(args)
        return remove(*args, **kwargs)

    monkeypatch.setattr(w.fs, "remove", record)
    return calls


def _begun(w, monkeypatch):
    """Stop after the journal row and before the blank, then reopen."""
    rt = w.open()
    cell = w.seed(rt)
    w.policy.excluded.add(w.space)

    def stop(*args, **kwargs):
        raise PowerLoss

    with monkeypatch.context() as patch:
        patch.setattr(w.fs, "write_text", stop)
        with pytest.raises(PowerLoss):
            rt.run_once()
    assert w.cache.pending_withdrawal(CID, w.space) and w.read() == cell
    rt.close()
    return w.open(), cell


def _settled(w, rt, how, kept, removes, pending):
    """Held: withdrawn. Otherwise nothing moves until this device holds the Agent again."""
    if how == "held":
        absent(w)
        assert len(removes) == 1 and not w.cache.withdrawals()
        return
    assert _state(w) == kept and not w.history and not removes
    assert bool(w.cache.withdrawals()) is pending
    assert "cell.withdrawal_failed" not in w.log.names()
    if how == "unreadable":
        w.policy.held = True
        rt.run_once()
        absent(w)
        assert len(removes) == 1 and not w.cache.withdrawals()
        return
    rt.run_once()
    assert _state(w)[:2] == kept[:2] and not w.history and not removes
    assert bool(w.cache.withdrawals()) is pending


@pytest.mark.parametrize("how", HANDOVERS)
@pytest.mark.parametrize("point", ["cached", "read"])
def test_handover_during_resumed_withdrawal_leaves_the_node(
    pub, monkeypatch, point, how
):
    w = pub
    rt, cell = _begun(w, monkeypatch)
    removes = _removes(w, monkeypatch)
    target, name = (
        (rt._agents, "membership_for")
        if point == "cached"
        else (w.fs, "read_text_snapshot")
    )
    step = getattr(target, name)
    armed = [True]
    kept = []

    def handover(*args, **kwargs):
        if not armed:
            return step(*args, **kwargs)
        armed.clear()
        if point == "read":
            _publish(w, how, cell)
        result = step(*args, **kwargs)
        if point == "cached":
            _publish(w, how, cell)
        kept.append(_leave(w, how))
        return result

    monkeypatch.setattr(target, name, handover)
    rt.run_once()
    _settled(w, rt, how, kept[0], removes, pending=True)


@pytest.mark.parametrize("how", HANDOVERS)
def test_handover_between_blank_and_remove_leaves_the_node(pub, monkeypatch, how):
    w = pub
    rt = w.open()
    cell = w.seed(rt)
    w.policy.excluded.add(w.space)
    removes = _removes(w, monkeypatch)
    advance = w.cache.advance_withdrawal
    kept = []

    def handover(*args):
        advance(*args)
        if not kept:
            _publish(w, how, cell)
            kept.append(_leave(w, how))

    monkeypatch.setattr(w.cache, "advance_withdrawal", handover)
    rt.run_once()
    _settled(w, rt, how, kept[0], removes, pending=True)


@pytest.mark.parametrize("how", HANDOVERS)
def test_handover_after_write_does_not_start_withdrawal(pub, monkeypatch, how):
    w = pub
    rt = w.open()
    cell = rt.ensure(SPEC)
    removes = _removes(w, monkeypatch)
    write = rt._mirror.write
    kept = []

    def handover(*args, **kwargs):
        result = write(*args, **kwargs)
        if not kept:
            w.policy.excluded.add(w.space)
            _publish(w, how, cell)
            kept.append(_leave(w, how))
        return result

    monkeypatch.setattr(rt._mirror, "write", handover)
    rt.run_once()
    _settled(w, rt, how, kept[0], removes, pending=False)


@pytest.mark.parametrize("how", HANDOVERS)
def test_handover_before_orphan_blank_recovery_leaves_the_node(pub, monkeypatch, how):
    w = pub
    cell = w.seed(w.start("peer"))
    w.fs.write_text(w.space, w.path, "{}")
    rt = w.open()
    removes = _removes(w, monkeypatch)
    publication = rt._agents.publication
    recover = publication.recover
    kept = []

    def handover(space, blank):
        if not kept:
            assert rt._agents.membership_for(AID, None) is True
            _publish(w, how, cell)
            kept.append(_leave(w, how))
        recover(space, blank)

    monkeypatch.setattr(publication, "recover", handover)
    rt.run_once()
    _settled(w, rt, how, kept[0], removes, pending=False)


@pytest.mark.parametrize("how", ["adopted", "unreadable", "held"])
def test_cancelled_withdrawal_is_released_only_by_the_holder(pub, monkeypatch, how):
    w = pub
    rt, cell = _begun(w, monkeypatch)
    w.policy.excluded.clear()
    read = rt._agents.membership_for
    kept = []

    def handover(*args):
        result = read(*args)
        if not kept:
            kept.append(_leave(w, how))
        return result

    monkeypatch.setattr(rt._agents, "membership_for", handover)
    rt.run_once()
    released = how == "held"
    assert bool(w.cache.withdrawals()) is not released
    assert bool(w.cache.copies(CID)) is not released
    assert _state(w) == kept[0] and not w.history
    if how == "unreadable":
        w.policy.held = True
        rt.run_once()
        assert not w.cache.withdrawals() and w.read() == cell and not w.history


def test_pending_local_retirement_keeps_the_holder_for_withdrawal(pub, monkeypatch):
    w = pub
    rt = w.open()
    w.seed(rt)
    gone = rt.retire(CID)
    w.policy.held = False
    write = rt._mirror.write

    def exclude(*args, **kwargs):
        result = write(*args, **kwargs)
        w.policy.excluded.add(w.space)
        return result

    monkeypatch.setattr(rt._mirror, "write", exclude)
    rt.run_once()
    absent(w)
    assert not w.cache.withdrawals() and rt.lookup(CID) == gone
