# Decisions (slice #1667, design group-share-incremental §6.1 "对照测试"):
# - Each case the reviewers found is one fixed trace.  The new share sends
#   through the test bus to its real peer; the old share sends to a model of
#   the same peer.  Like ``GroupExchange.receive``, the model refuses a
#   snapshot whose last entry is older than the one it holds, and keeps an
#   accepted one 60 s.  Every wake compares what both handed over, and the
#   groups and entry ids each peer holds.
# - A lost notice is found only by the check, so until then the two shares may
#   differ.  ``wake`` compares nothing, only the peers, or everything; a case
#   says which, and from when.
# - The cases build their groups with the store's own operations, so a plain
#   text document, a move or a removal is what the daemon would see.
# - A home of another device is joined and detached with the store's own calls;
#   ``detach_space`` is the step of ``purge_space`` that removes the space.  A
#   reopened store is a new facade object over the same store with a rebuilt
#   registry: the index sees a facade it does not know, as after a restart.
"""Fixed traces: the new share sends what the old one sent, and its peer shows the same groups."""

from __future__ import annotations

from dataclasses import replace
import json
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from mobe.core.app.composition.cells import CellSpaces
from mobe.core.domain.messaging.conversations.groups.index import GroupView
from mobe.core.domain.messaging.interface import GroupEntry, GroupLog, RecordUnavailable, has_seat, ordered
from mobe.core.domain.messaging.conversations.record.blocks import append_blocks, block_path, update_blocks
from mobe.core.runtime.ports import DocumentChanges
from mobe.kernel import mint_group_id
from tests.daemon.orgfs.coordinator.support import Cluster, Node

from ..support import Share
from .old_sync import OldShare

VIEW_SECONDS = 60
MISSED = "group.share_missed_change"


class Pair:
    """The new share with its real peer, and the old share with a model of that peer."""

    def __init__(self, share: Share) -> None:
        self.share, self.fs = share, share.fs
        self.old: list[tuple[str, str, list[str]]] = []
        self.seen: dict[str, float] = {}
        self.latest: dict[str, list[str]] = {}
        self.held: dict[str, tuple[str, ...]] = {}
        self._last: dict[str, Any] = {}
        self.got: dict[str, list[str]] = {}
        self.before = OldShare(share.app, share.first.local, SimpleNamespace(send=self._old))
        self.homes: tuple[str, ...] = ()
        lookup = share.placement.read_spaces
        share.patch.setattr(share.placement, "read_spaces", lambda fs, authority: (*lookup(fs, authority), *self.homes))

    def _old(self, _route: Any, cid: str, action: str, data: Any) -> bool:
        self.old.append((cid, action, list(data)))
        if action != "snapshot":
            self.seen.pop(cid, None)
            return True
        rows = ordered(entry for line in data if (entry := GroupEntry.from_line(line)) is not None)
        held = self.held.get(cid) if cid in self._shown() else None
        if held is not None and self._last[cid] > rows[-1].order:
            return False
        self.seen[cid] = self.share.clock[0]
        self.latest[cid] = list(data)
        self.held[cid] = tuple(row.entry_id for row in rows)
        self._last[cid] = rows[-1].order
        return True

    def _shown(self) -> set[str]:
        now = self.share.clock[0]
        return {cid for cid, at in self.seen.items() if now - at < VIEW_SECONDS}

    def home(self) -> str:
        """A second readable home of the owner."""

        space = self.fs.create_space("second home").space_id
        self.fs.mkdir(space, "conversations")
        self.homes = (*self.homes, space)
        return space

    def block_group(self, cid: str | None = None) -> str:
        """A copy of the seated group, written as a block map in one commit."""

        cid = cid or mint_group_id()
        rows = self.share.log.read_status(self.share.cid).entries
        lines = {row.entry_id: replace(row, conversation_id=cid).to_line().rstrip() for row in rows}
        update_blocks(self.fs, self.share.space_id, cid, lambda values: values.update(lines))
        return cid

    def silenced(self, work: Any) -> Any:
        """*work* while the index is told nothing."""

        [watch] = self.fs._document_feed.watches
        sink = watch.sink
        watch.sink = lambda *_args: None
        try:
            return work()
        finally:
            watch.sink = sink

    def text_group(self, space: str | None = None, cid: str | None = None, extra: tuple[Any, ...] = ()) -> str:
        """A copy of the seated group with *extra* rows, written as an ordinary text document."""

        cid = cid or mint_group_id()
        rows = (*self.share.log.read_status(self.share.cid).entries, *extra)
        values = {row.entry_id: replace(row, conversation_id=cid).to_line().rstrip() for row in rows}
        self.fs.write_text(space or self.share.space_id, block_path(cid), json.dumps(values), blocks=False)
        return cid

    def wake(self, seconds: float = 0, compare: str = "all") -> list[str]:
        """One wake of each share after *seconds*; the groups the new one sent."""

        self.share.clock[0] += seconds
        new = self.share.sync()
        self.got.update((cid, data) for cid, action, data in new if action == "snapshot")
        self.old.clear()
        self.before.sync()
        if compare == "all":
            assert new == self.old
        if compare in ("all", "peer"):
            views = self.share.second.current()
            assert set(views) == self._shown()
            assert {cid: tuple(row.entry_id for row in view[2].entries) for cid, view in views.items()} == {
                cid: self.held[cid] for cid in views
            }
        return [cid for cid, _action, _data in new]

    def run(self, until: float, every: float = 5, compare: str = "all") -> None:
        start = self.share.clock[0]
        while self.share.clock[0] - start < until:
            self.wake(every, compare)

    def until_the_check(self) -> list[str]:
        """Wakes that compare nothing, up to and with the next check; what that one sent."""

        due = self.share.first.checked + 300
        while self.share.clock[0] + 5 < due:
            self.wake(5, compare="none")
        return self.wake(5, compare="none")


@pytest.fixture
def pair(share: Share) -> Pair:
    share.seat()
    made = Pair(share)
    made.wake()
    return made


GONE = {
    "moved": lambda fs, space, cid: fs.move(space, block_path(cid), f"{cid}.aside"),
    "trashed": lambda fs, space, cid: fs.remove(space, block_path(cid)),
    "deleted": lambda fs, space, cid: fs.remove(space, block_path(cid), permanent=True),
}


@pytest.mark.parametrize("how", GONE)
def test_a_plain_text_group_that_goes_away_is_not_shared_any_more(pair: Pair, how: str) -> None:
    cid = pair.text_group()
    assert cid in pair.wake()
    GONE[how](pair.fs, pair.share.space_id, cid)
    pair.run(620)
    assert cid not in pair.share.second.current()


@pytest.mark.parametrize("how", GONE)
def test_a_plain_text_copy_that_goes_away_leaves_the_other_home(pair: Pair, how: str) -> None:
    pair.share.say("first")
    pair.share.say("last")
    first, last = [row for row in pair.share.log.read_status(pair.share.cid).entries if not row.system][-2:]
    unique = replace(first, entry_id="only-in-the-copy", created_at_ms=(first.created_at_ms + last.created_at_ms) // 2)
    assert first.created_at_ms < unique.created_at_ms < last.created_at_ms
    other = pair.home()
    cid = pair.text_group()
    pair.text_group(other, cid, (unique,))
    pair.wake(21)
    assert unique.entry_id in pair.held[cid]
    GONE[how](pair.fs, other, cid)
    assert cid in pair.wake(5)
    record = pair.share.log.indexed().read(cid)
    assert [part.present for part in record.parts] == [True, False]
    assert unique.entry_id not in {row.entry_id for row in record.read.entries}
    assert unique.entry_id not in pair.held[cid]
    pair.run(100)
    assert cid in pair.share.second.current()


def test_a_home_that_never_held_the_group_costs_no_build(pair: Pair) -> None:
    pair.home()
    built = len(pair.share.built())
    pair.share.say("one")
    pair.share.say("two")
    assert pair.share.cid in pair.wake()
    assert len(pair.share.built()) == built


def test_a_group_added_while_its_notice_was_lost_is_shared_from_the_check(pair: Pair) -> None:
    cid = pair.silenced(pair.block_group)
    assert cid not in pair.wake(5, compare="none")
    assert cid in pair.until_the_check()
    assert pair.share.count(MISSED) == 1
    pair.run(120, compare="peer")


def test_a_group_removed_while_its_notice_was_lost_stops_at_the_check(pair: Pair) -> None:
    cid = pair.block_group()
    pair.wake(21)
    pair.silenced(lambda: pair.fs.remove(pair.share.space_id, block_path(cid)))
    assert cid not in pair.until_the_check()
    assert pair.share.count(MISSED) == 1
    pair.run(VIEW_SECONDS, compare="none")
    pair.run(120)


def test_a_message_whose_notice_was_lost_is_sent_from_the_check(pair: Pair) -> None:
    written = pair.silenced(lambda: pair.share.say("nobody is told"))
    pair.until_the_check()
    assert written in "".join(pair.got[pair.share.cid]) and pair.share.count(MISSED) == 1
    pair.run(120, compare="peer")


def test_a_group_added_during_the_check_is_not_a_miss(pair: Pair) -> None:
    real, landed = type(pair.share.log).read_status, []
    cid = mint_group_id()

    def between(log: Any, read: str) -> Any:
        if not landed:
            landed.append(cid)
            pair.share.elsewhere(lambda: pair.block_group(cid))
        return real(log, read)

    checked = pair.share.first.checked
    while pair.share.clock[0] + 5 < checked + 300:
        pair.wake(5, compare="none")
    pair.share.patch.setattr(type(pair.share.log), "read_status", between)
    pair.wake(5, compare="none")
    assert pair.share.first.checked > checked
    pair.share.patch.setattr(type(pair.share.log), "read_status", real)
    assert landed and pair.share.count(MISSED) == 0
    assert cid in pair.wake(5, compare="none")


FAILED = "group.share_check_failed"


def _unreadable(pair: Pair, cid: str) -> list[bool]:
    """Reads of *cid* fail while the returned switch holds True."""

    switch = [True]
    for name in ("read_text", "read_blocks_since"):
        real = getattr(pair.fs, name)

        def read(space: str, path: Any, *rest: Any, real: Any = real) -> Any:
            if switch[0] and path == block_path(cid):
                raise OSError("the read failed on purpose")
            return real(space, path, *rest)

        pair.share.patch.setattr(pair.fs, name, read)
    return switch


def test_a_group_the_check_cannot_read_stops_until_a_read_succeeds(pair: Pair) -> None:
    cid, peer = pair.share.cid, pair.share.second
    healthy = pair.block_group()
    pair.wake(21)
    switch = _unreadable(pair, cid)
    last = gone = checked = None
    while checked is None or pair.share.clock[0] < checked + VIEW_SECONDS:
        sent = pair.wake(5, compare="none")
        now = pair.share.clock[0]
        if checked is None and pair.share.count(FAILED):
            checked = now
        if cid in sent:
            assert checked is None
            last = now
        if gone is None and cid not in peer.current():
            gone = now
        assert healthy in peer.current()
    assert last is not None and last < checked and gone == last + VIEW_SECONDS
    pair.run(120)
    switch[0] = False
    assert cid in pair.wake(5)
    pair.run(120)
    assert pair.share.count(MISSED) == 0


def test_a_failed_listing_is_tried_again_and_sends_nothing_meanwhile(pair: Pair) -> None:
    real, broken = pair.fs.listdir, [False]

    def listdir(space: str, path: str, *rest: Any, **options: Any) -> Any:
        if broken[0]:
            raise OSError("the listing failed on purpose")
        return real(space, path, *rest, **options)

    pair.share.patch.setattr(pair.fs, "listdir", listdir)
    checked = pair.share.first.checked
    while pair.share.clock[0] + 5 < checked + 300:
        pair.wake(5)
    broken[0] = True
    for _ in range(4):
        pair.share.clock[0] += 5
        assert pair.share.sync() == []
        with pytest.raises(Exception):
            pair.before.sync()
    assert pair.share.count(FAILED) == 4 and pair.share.first.checked == checked
    broken[0] = False
    assert pair.share.cid in pair.wake(5, compare="peer")
    assert pair.share.first.checked > checked


def test_an_earlier_copy_without_the_seat_ends_the_share_like_before(pair: Pair) -> None:
    cid = pair.share.cid
    [seat] = [row for row in pair.share.log.read_status(cid).entries if row.system and row.system.seat]
    other = pair.home()
    rows = {row.entry_id: row for row in pair.share.log.read_status(cid).entries}
    rows[seat.entry_id] = replace(
        seat, created_at_ms=seat.created_at_ms - 10, system=replace(seat.system, scope=None, seat=None)
    )
    lines = {key: row.to_line().rstrip() for key, row in rows.items()}
    update_blocks(pair.fs, other, cid, lambda values: values.update(lines))
    assert not any(row.system and row.system.seat for row in pair.share.log.read_status(cid).entries)
    pair.run(620)
    built = len(pair.share.built())
    pair.share.say("after the merge")
    pair.wake(5)
    assert len(pair.share.built()) == built and pair.share.count(MISSED) == 0


def _kept(pair: Pair) -> set[str]:
    """Every group the index or the share still holds something of."""

    feed = pair.share.index._feed
    return {*feed.records, *feed.refreshing, *(key[0] for key in pair.share.first.settled)}


def test_a_group_that_left_every_home_leaves_nothing_behind(pair: Pair) -> None:
    cid = pair.block_group()
    pair.wake(21)
    pair.fs.remove(pair.share.space_id, block_path(cid))
    pair.until_the_check()
    assert cid not in _kept(pair) and pair.share.cid in _kept(pair)


def test_a_moved_parent_leaves_nothing_behind(pair: Pair) -> None:
    pair.block_group()
    pair.wake(21)
    pair.fs.move(pair.share.space_id, "conversations", "aside")
    pair.wake(5)
    pair.until_the_check()
    assert _kept(pair) == set()


class Reopened(DocumentChanges):
    """Another facade object over the same store."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def watch_documents(self, prefix: str, sink: Any) -> Any:
        return self.inner.watch_documents(prefix, sink)

    def read_blocks_since(self, space_id: str, path: str, cursor: object | None = None) -> Any:
        return self.inner.read_blocks_since(space_id, path, cursor)


def _joining(pair: Pair, cid: str | None, extra: Any = None) -> Iterator[Any]:
    """A home of the same owner on another device, holding group *cid* or none, replicated but not joined yet."""

    fs = pair.fs
    other = Node(fs.author, "node-z")
    home = CellSpaces(other.fs).private_space(fs.author).space_id
    other.fs.mkdir(home, "conversations")
    if cid is not None:
        rows = [*pair.share.log.read_status(pair.share.cid).entries, *([extra] if extra else [])]
        lines = {row.entry_id: replace(row, conversation_id=cid).to_line().rstrip() for row in rows}
        append_blocks(other.fs, home, cid, lines)
    fs.begin_join(home)
    Cluster(home, [other, SimpleNamespace(fs=fs, node_id="node-y")]).settle()
    yield SimpleNamespace(home=home, cid=cid, extra=extra)
    other.close()


@pytest.fixture
def device(pair: Pair) -> Iterator[Any]:
    """A home of the same owner on another device, holding its own seated group."""

    yield from _joining(pair, mint_group_id())


@pytest.fixture
def empty_device(pair: Pair) -> Iterator[Any]:
    """A home of the same owner on another device, without any group."""

    yield from _joining(pair, None)


@pytest.fixture
def copy_device(pair: Pair) -> Iterator[Any]:
    """A home of the same owner on another device, holding the shared group with one more message."""

    pair.share.say("before the join")
    pair.wake(5)
    rows = pair.share.log.read_status(pair.share.cid).entries
    spoken = next(row for row in rows if not row.system)
    extra = replace(spoken, entry_id="only-in-the-joined-home", created_at_ms=rows[-1].created_at_ms + 1)
    yield from _joining(pair, pair.share.cid, extra)


def test_a_joined_and_a_detached_home_reach_the_peer_like_before(pair: Pair, device: Any) -> None:
    pair.run(30)
    assert device.cid not in pair.share.second.current()
    pair.fs.complete_join(device.home)
    assert device.cid in pair.wake(5)
    pair.run(60)
    assert pair.fs.detach_space(device.home)
    assert device.cid not in pair.wake(5)
    pair.run(VIEW_SECONDS + 300)
    assert device.cid not in pair.share.second.current() and pair.share.count(MISSED) == 0


def test_a_reopened_store_starts_a_new_index_and_sends_the_same(pair: Pair) -> None:
    other = pair.block_group()
    pair.wake(21)
    space = pair.share.space_id
    with pair.fs._space_lock(space):
        pair.fs._require_rebuild(pair.fs._space(space), pair.fs._registry(space))
        pair.fs._deliver_changes(space)
    pair.share.placement._fs = Reopened(pair.fs)
    pair.wake(5)
    pair.share.say("after the reopen")
    pair.fs.remove(space, block_path(other))
    pair.run(VIEW_SECONDS + 300)
    assert pair.share.index._feed.fs is pair.share.placement._fs
    assert pair.share.count(MISSED) == 0


@pytest.mark.parametrize("notice", ["told", "not yet told"])
def test_a_home_that_joins_during_the_check_is_not_a_miss(pair: Pair, copy_device: Any, notice: str) -> None:
    listed, joined, deliver = GroupView.groups, [], pair.fs._deliver_all

    def groups(view: Any) -> Any:
        found = listed(view)
        if not joined:
            joined.append(True)
            if notice != "told":
                pair.share.patch.setattr(pair.fs, "_deliver_all", lambda *_args: None)
            pair.share.elsewhere(lambda: pair.fs.complete_join(copy_device.home))
        return found

    checked = pair.share.first.checked
    while pair.share.clock[0] + 5 < checked + 300:
        pair.wake(5, compare="none")
    pair.share.patch.setattr(GroupView, "groups", groups)
    pair.wake(5, compare="none")
    pair.share.patch.setattr(GroupView, "groups", listed)
    pair.share.patch.setattr(pair.fs, "_deliver_all", deliver)
    assert joined and pair.share.first.checked > checked
    pair.wake(5, compare="none")
    assert copy_device.extra.entry_id in "".join(pair.got[pair.share.cid])
    assert pair.share.count(MISSED) == 0


def test_a_group_whose_first_read_failed_leaves_no_lock_when_it_goes(pair: Pair) -> None:
    real, failed = pair.fs.read_blocks_since, []

    def once(space: str, path: str, *rest: Any) -> Any:
        if path == block_path(cid) and not failed:
            failed.append(path)
            raise OSError("the first read failed on purpose")
        return real(space, path, *rest)

    pair.share.patch.setattr(pair.fs, "read_blocks_since", once)
    cid = pair.block_group()
    pair.wake(5, compare="none")
    assert failed and cid in pair.share.first.due and cid in pair.share.index._feed.refreshing
    pair.fs.move(pair.share.space_id, "conversations", "aside")
    pair.wake(5, compare="none")
    pair.wake(301, compare="none")
    assert cid not in _kept(pair) and cid not in pair.share.first.due


def test_retiring_a_group_keeps_the_lock_a_reader_already_took(pair: Pair) -> None:
    feed, cid = pair.share.index._feed, pair.share.cid
    taken = feed.borrow(cid)
    pair.fs.move(pair.share.space_id, "conversations", "aside")
    pair.wake(5, compare="none")
    assert cid not in feed.records
    assert feed.borrow(cid) is taken
    feed.give_back(cid)
    feed.give_back(cid)
    pair.wake(301, compare="none")
    assert cid not in feed.refreshing


def _escaped_seat(pair: Pair) -> str:
    """A group without a seat, warmed; then its seat row arrives with the key escaped."""

    rows = pair.share.log.read_status(pair.share.cid).entries
    seat = next(row for row in rows if row.system and row.system.seat)
    cid = mint_group_id()
    lines = {row.entry_id: replace(row, conversation_id=cid).to_line().rstrip() for row in rows if row is not seat}
    update_blocks(pair.fs, pair.share.space_id, cid, lambda values: values.update(lines))
    pair.wake(5, compare="none")
    line = replace(seat, conversation_id=cid).to_line().rstrip().replace('"seat"', '"\\u0073eat"')
    update_blocks(pair.fs, pair.share.space_id, cid, lambda values: values.update({seat.entry_id: line}))
    assert has_seat(pair.share.log.read_status(cid)) and not pair.share.log.indexed().read(cid).shared
    return cid


def _at_the_check(pair: Pair, during: Any) -> None:
    """Wake up to the check; *during* runs once, right after the check's listing."""

    listed, done = GroupView.groups, []

    def groups(view: Any) -> Any:
        found = listed(view)
        if not done:
            done.append(True)
            during()
        return found

    checked = pair.share.first.checked
    while pair.share.clock[0] + 5 < checked + 300:
        pair.wake(5, compare="none")
    pair.share.patch.setattr(GroupView, "groups", groups)
    pair.wake(5, compare="none")
    pair.share.patch.setattr(GroupView, "groups", listed)
    assert done and pair.share.first.checked > checked


def _join(pair: Pair, device: Any, notice: bool = True) -> None:
    deliver = pair.fs._deliver_all
    if not notice:
        pair.share.patch.setattr(pair.fs, "_deliver_all", lambda *_args: None)
    pair.share.elsewhere(lambda: pair.fs.complete_join(device.home))
    pair.share.patch.setattr(pair.fs, "_deliver_all", deliver)


def test_a_join_during_the_check_does_not_delay_a_repair(pair: Pair, empty_device: Any) -> None:
    cid = _escaped_seat(pair)
    _at_the_check(pair, lambda: _join(pair, empty_device))
    assert cid in pair.share.second.current()


def test_a_failed_home_lookup_during_a_repair_is_a_failed_check(pair: Pair, empty_device: Any) -> None:
    cid = _escaped_seat(pair)
    real, failing = GroupLog.indexed, []

    def indexed(log: Any) -> Any:
        if failing:
            failing.clear()
            raise RecordUnavailable("the lookup failed on purpose")
        return real(log)

    pair.share.patch.setattr(GroupLog, "indexed", indexed)
    _at_the_check(pair, lambda: (_join(pair, empty_device), failing.append(True)))
    pair.wake(5, compare="none")
    assert cid in pair.share.second.current()
    assert pair.share.count(FAILED) == 1


@pytest.mark.parametrize("notice", [True, False])
def test_a_join_after_a_confirmed_repair_keeps_the_miss(pair: Pair, empty_device: Any, notice: bool) -> None:
    cid = _escaped_seat(pair)
    exchange_, armed = pair.share.first, []
    keep = exchange_._keep

    def kept(group: str, record: Any) -> None:
        keep(group, record)
        if armed and group == cid:
            armed.clear()
            _join(pair, empty_device, notice)

    pair.share.patch.setattr(exchange_, "_keep", kept)
    _at_the_check(pair, lambda: armed.append(True))
    assert cid in pair.share.second.current()
    assert [fields["groupId"] for fields in pair.share.fields(MISSED)] == [cid]
