"""A device that was away for the whole thirty days comes back after the record is gone.

Each test starts where nothing explains the Agent any more: its device deleted the
record and the local cell, and the other replica never saw the retirement. ``Seen`` is
the organization's Agent list as a device reads it from its own store, with the
owner's binding given. Where the stores merge two changes of one document the result
differs from world to world, so those tests open new worlds until both results came.

What these tests state and do not excuse:
- a second device of this version keeps the living cell in its own cache, because the
  only document that could correct it is gone; it writes nothing;
- a release that writes the document again makes the Agent visible to everybody, and
  the device that destroyed it takes the document like any other device's. No record
  is left to remove it (#1690).
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.domain.cells.codec import decode, encode
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.org_agents import OrgAgentView, SpaceBinding
from mobe.core.domain.cells.runtime.layout import cell_path
from tests.daemon.cells.runtime.cell_runtime_support import (
    authority_for,
    write_as_older_release,
)
from tests.daemon.cells.runtime.retirement.expiry.test_expiry import (
    DAY,
    T0,
    gone,
    passes,
)
from tests.daemon.cells.runtime.retirement.expiry.test_expiry import clock as clock
from tests.daemon.cells.runtime.retirement.test_retirement import (
    missing,
    open_world,
    path,
    read,
)
from tests.daemon.cells.runtime.retirement.test_retirement import world as world
from tests.daemon.orgfs.coordinator.support import OWNER

WORLDS = 40


class Seen:
    def __init__(self, fs):
        binding = SpaceBinding({authority_for(OWNER): OWNER}, "verified")
        bindings = SimpleNamespace(
            resolve=lambda space: binding, keep_only=lambda found: None
        )
        self.fs = fs
        self.view = OrgAgentView(fs, bindings)

    def scan(self, sid):
        self.view.refresh(CellSpaces(self.fs).read_spaces())
        found = self.view.agents(sid)
        assert not found.failed and not found.missing and not found.ambiguous
        return found


def away(w, now, *, second=False):
    """Our device finishes the expiry alone; the other replica keeps the living document."""
    cid = w.a.cell_id
    peer = log = None
    if second:
        peer, log = w.start(w.registry("second", "second"), "second-cache", w.peer)
        passes(peer, 2)
    live = read(w.peer, w.sid, w.a)
    assert not live.retired and live.param("agent.device") == "node"
    views = [Seen(fs) for fs in (w.fs, w.peer, w.member)]
    for view in views:
        (row,) = view.scan(w.sid).cells
        assert (row.agent_id, row.writer, row.cell) == (w.a.agent_id, OWNER, live)
    assert peer is None or peer.lookup(cid) == live
    assert w.reg.destroy("worker", cleanup_reason="destroyed")
    w.rt.run_once()
    assert read(w.fs, w.sid, w.a).retired
    now[0] = T0 + 30 * DAY
    passes(w.rt)
    gone(w.reg, w.rt, cid)
    missing(w.fs, w.sid, path(w.a))
    assert read(w.peer, w.sid, w.a) == read(w.member, w.sid, w.a) == live
    assert w.log.names() == []
    return SimpleNamespace(peer=peer, log=log, live=live, views=views, cid=cid)


def settle(w, s):
    for _ in range(3):
        w.sync()
        for rt in (w.rt, s.peer):
            if rt is not None:
                rt.run_once()
    w.sync()


def documents(w, a):
    """The Agent's documents in both layouts, which must be the same in every store."""
    found = []
    for fs in (w.fs, w.peer, w.member):
        rows = {
            row.path: (str(row.version), fs.read_text(w.sid, row.path)[0])
            for row in fs.listdir(w.sid, "id:root", recursive=True)
            if row.path in (path(a), cell_path("agent", a.cell_id)) and not row.deleted
        }
        found.append(rows)
    assert found[0] == found[1] == found[2]
    return found[0]


def unexplained(w, s):
    """Our device holds nothing of the Agent and no record came back."""
    assert w.reg.cell_cleanups() == () and w.reg.get_by_agent_id(w.a.agent_id) is None
    assert s.cid not in w.rt.dirty() and not w.rt._cache.withdrawals()
    assert "cell.pass_failed" not in w.log.names()


def stays(w, s, before):
    """Further passes write nothing and log nothing."""
    logged = (len(w.log.events), s.log and len(s.log.events))
    settle(w, s)
    assert documents(w, w.a) == before
    assert logged == (len(w.log.events), s.log and len(s.log.events))


def test_replica_with_only_the_old_state_brings_nothing_back(world, clock):
    w = world
    s = away(w, clock)
    settle(w, s)
    assert documents(w, w.a) == {}
    for view in s.views:
        found = view.scan(w.sid)
        assert found.cells == () and found.unverified == 0
    assert w.rt.lookup(s.cid) is None and w.log.names() == []
    unexplained(w, s)
    stays(w, s, {})


@pytest.mark.parametrize("change", ["renamed", "rewritten"])
def test_offline_change_of_the_document_lists_nobody_and_our_device_stays_quiet(
    tmp_path, change
):
    seen = {}
    for number in range(WORLDS):
        with open_world(tmp_path / str(number)) as w:
            now = [T0]
            w.reg._clock = lambda: now[0]
            s = away(w, now)
            changed = (
                replace(s.live, name="edited-offline", revision=99)
                if change == "renamed"
                else replace(s.live, revision=s.live.revision + 1)
            )
            w.peer.write_text(w.sid, path(w.a), encode(changed))
            settle(w, s)
            left = documents(w, w.a)
            assert w.rt.lookup(s.cid) is None
            unexplained(w, s)
            if left:
                ((where, (_version, text)),) = left.items()
                assert where == path(w.a) and text.strip() != "{}"
                with pytest.raises(CellError):
                    decode(text)
                assert w.log.names() == ["cell.document_rejected"]
            else:
                assert w.log.names() == []
            for view in s.views:
                found = view.scan(w.sid)
                assert found.cells == () and found.unverified == len(left)
            stays(w, s, left)
            seen["merged" if left else "removed"] = number
        if len(seen) == 2:
            break
    assert set(seen) == {"merged", "removed"}


def test_second_device_with_the_living_cell_writes_nothing_and_keeps_its_cache(
    world, clock
):
    w = world
    s = away(w, clock, second=True)
    passes(s.peer)
    assert read(w.peer, w.sid, w.a) == s.live
    settle(w, s)
    assert documents(w, w.a) == {}
    for view in s.views:
        found = view.scan(w.sid)
        assert found.cells == () and found.unverified == 0
    assert w.rt.lookup(s.cid) is None and w.log.names() == []
    unexplained(w, s)
    assert s.peer.lookup(s.cid) == s.live and s.cid in s.peer.index().cells
    assert s.cid not in s.peer.dirty() and s.log.names() == []
    stays(w, s, {})
    assert s.peer.lookup(s.cid) == s.live


@pytest.mark.parametrize("layout", ["old", "current"])
def test_older_release_that_writes_the_document_again_makes_the_agent_visible(
    world, clock, layout
):
    w = world
    s = away(w, clock)
    again = replace(s.live, revision=s.live.revision + 1)
    if layout == "old":
        where = cell_path("agent", s.cid)
        write_as_older_release(w.peer, w.sid, where, encode(again), OWNER)
    else:
        where = path(w.a)
        w.sync()
        assert documents(w, w.a) == {}
        w.peer.write_text(w.sid, where, encode(again), create_only=True)
    settle(w, s)
    left = documents(w, w.a)
    assert list(left) == [where] and decode(left[where][1]) == again
    for view in s.views:
        found = view.scan(w.sid)
        (row,) = found.cells
        assert (row.agent_id, row.writer, row.cell) == (w.a.agent_id, OWNER, again)
        assert found.unverified == 0
    assert w.rt.lookup(s.cid) == again and s.cid in w.rt.index().cells
    assert w.log.names() == []
    unexplained(w, s)
    stays(w, s, left)
    assert w.rt.lookup(s.cid) == again
