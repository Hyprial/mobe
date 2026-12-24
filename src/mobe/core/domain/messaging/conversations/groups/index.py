# Decisions (slice #1667, design group-share-incremental §2.3, §2.5):
# - One ``GroupIndex`` per daemon, held by the conversation placement.  It has
#   no thread: a reader compares counters, takes the published record when they
#   did not move, else refreshes that group itself under the group's lock.
# - Counters are read before blocks, and a notice arrives before the write
#   returns, so a commit during a refresh moves the counter past the published
#   record and a writer always reads its own write.
# - Lock order: conversation write lock, group refresh lock, space lock.  A
#   notice runs under the space lock and takes only the leaf lock ``guard``.
#   Never read the index while holding a space lock.
# - Everything known belongs to one facade (``_Feed``).  A new facade starts
#   empty with its own watch, because the old watch says nothing about it.
# - A part holds the keys of its seat entries, not a flag, so a removed key
#   alone tells whether the last seat is gone.
# - Lines written by ``GroupEntry.to_line`` hold the literal ``"seat"`` exactly
#   when the entry has one, so other lines are not parsed.  A line that spells
#   the key another way is found by the full check, which builds the record.
# - ``_build`` is the only place that makes parsed entries from whole
#   documents.  It reuses whole texts already in hand and reads the others.
# - Whether a space holds the document is kept apart from its cursor: a plain
#   text document has no cursor.  A space that never held it costs one lookup
#   that finds nothing, no parse and no build, which with several homes is the
#   usual case; one that held it and lost it
#   drops its part, seats and entries included.
# - A facade without ``DocumentChanges`` gets the full read on every call.
# - A seat in a part only says that the group may be shared.  It is shared when
#   the merged entries still hold one: an earlier copy of the same entry
#   without the seat wins the merge.  The parts stay parsed while any holds a
#   seat, so such a group is not built again on every change.
# - The results of manual member changes (``member-op:`` blocks) are kept for
#   every group, with a seat or not: two homes that hold different results for
#   one operation make the full read fail, and the index fails the same way.
#   There are few and they are not projected.  Both reads sort them, because
#   changed keys do not tell the order of the blocks in the document.
# - A listing is the authority on which groups exist: ``retire`` forgets the
#   record and the lock of every other group, under that group's lock, so a
#   history no space holds any more is not kept for the life of the facade.
#   A group with a lock and no record (its first read failed) goes as well.
# - A group's lock is borrowed under ``guard`` and given back in ``finally``;
#   it is dropped only while nobody holds or waits for it, so two readers of
#   one group never get two locks.  Nobody waits for it while holding ``guard``.
#   The count holds for exceptions while the lock is taken and used, not for
#   an interruption injected between two bytecodes of ``borrow`` and ``try``.
"""One incrementally refreshed record per group, shared by every reader."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from itertools import chain
import threading
from typing import Any

from mobe.core.domain.messaging.conversations.groups.log import GroupLog, GroupRead
from mobe.core.domain.messaging.conversations.groups.membership import RESULT_PREFIX
from mobe.core.domain.messaging.conversations.groups.model import GroupEntry, fold_ordered, ordered
from mobe.core.domain.messaging.conversations.record.blocks import ROOT, SUFFIX, block_path
from mobe.core.domain.messaging.conversations.record.contracts import RecordUnavailable, record_failure
from mobe.core.domain.messaging.conversations.record.kinds import (
    EDIT_KEY_PREFIX,
    EMPTY_OVERLAYS,
    PUBLISH_KEY_PREFIX,
    PUBLISH_RIGHT_KEY_PREFIX,
    BlockOverlays,
    merge_overlays,
    parse_block_overlays,
)
from mobe.core.runtime.ports import BlockRead, DocumentChanges, DocumentWatch, StorageError
from mobe.kernel import is_group_id_segment

_LINK = "group"
_SEAT = '"seat"'
_OVERLAY_PREFIXES = (EDIT_KEY_PREFIX, PUBLISH_KEY_PREFIX, PUBLISH_RIGHT_KEY_PREFIX)
_Stamp = tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Part:
    """What one space holds of a group; ``entries`` only for a shared group."""

    cursor: object | None = None
    present: bool = False
    seats: frozenset[str] = frozenset()
    linked: bool = False
    pending: bool = False
    entries: Mapping[str, GroupEntry] | None = None
    overlays: BlockOverlays = EMPTY_OVERLAYS
    results: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class GroupRecord:
    """One published state of a group; ``read`` is there when it has a seat."""

    spaces: tuple[str, ...]
    stamp: _Stamp
    parts: tuple[_Part, ...] = ()
    read: GroupRead | None = None
    parsed: bool = False

    @property
    def shared(self) -> bool:
        return self.read is not None


@dataclass(eq=False, slots=True)
class _Slot:
    """The refresh lock of one group and how many readers hold or wait for it."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    users: int = 0


@dataclass(eq=False, slots=True)
class _Feed:
    """The counters and records of one facade."""

    fs: Any
    guard: threading.Lock = field(default_factory=threading.Lock)
    sequence: int = 0
    everything: int = 0
    moved: OrderedDict[tuple[str, str], int] = field(default_factory=OrderedDict)
    records: dict[str, GroupRecord] = field(default_factory=dict)
    refreshing: dict[str, _Slot] = field(default_factory=dict)
    watch: DocumentWatch | None = None

    def notice(self, space: str, paths: frozenset[str] | None) -> None:
        with self.guard:
            self.sequence += 1
            if paths is None:
                self.everything = self.sequence
                return
            for path in paths:
                name = path.removeprefix(f"{ROOT}/").removesuffix(SUFFIX)
                if is_group_id_segment(name) and path == block_path(name):
                    self.moved[space, name] = self.sequence
                    self.moved.move_to_end((space, name))

    def stamp(self, spaces: Sequence[str], group_id: str) -> _Stamp:
        with self.guard:
            return (self.everything, *(self.moved.get((space, group_id), 0) for space in spaces))

    def since(self, sequence: int) -> tuple[int, frozenset[str] | None]:
        with self.guard:
            if self.everything > sequence:
                return self.sequence, None
            found = set()
            for (_space, group_id), moved in reversed(self.moved.items()):
                if moved <= sequence:
                    break
                found.add(group_id)
            return self.sequence, frozenset(found)

    def borrow(self, group_id: str) -> threading.Lock:
        """The group's lock; it stays the group's until ``give_back``."""

        with self.guard:
            slot = self.refreshing.setdefault(group_id, _Slot())
            slot.users += 1
            return slot.lock

    def give_back(self, group_id: str) -> None:
        with self.guard:
            self.refreshing[group_id].users -= 1

    @contextmanager
    def locked(self, group_id: str) -> Iterator[None]:
        lock = self.borrow(group_id)
        try:
            with lock:
                yield
        finally:
            self.give_back(group_id)

    def drop(self, group_id: str) -> None:
        """Forget the group's lock when nobody holds or waits for it."""

        with self.guard:
            slot = self.refreshing.get(group_id)
            if slot is not None and slot.users == 0:
                del self.refreshing[group_id]


class GroupIndex:
    """The records of every group this daemon holds."""

    def __init__(self, report: Callable[..., None] | None = None) -> None:
        self._report = report
        self._opening = threading.Lock()
        self._feed: _Feed | None = None
        self._closed = False

    def close(self) -> None:
        """End the watch; a later read fails like a closed placement."""

        with self._opening:
            self._closed = True
            feed, self._feed = self._feed, None
        if feed is not None and feed.watch is not None:
            feed.watch.close()

    def view(self, log: GroupLog, fs: Any, spaces: tuple[str, ...]) -> GroupView:
        """The groups of *log* over *spaces*."""

        return GroupView(log, self, fs, spaces)

    def feed(self, fs: Any) -> _Feed | None:
        """The counters for *fs*, or None when it does not report changes."""

        if not isinstance(fs, DocumentChanges):
            return None
        feed = self._feed
        if feed is not None and feed.fs is fs:
            return feed
        with self._opening:
            if self._closed:
                raise RecordUnavailable("closed")
            old = self._feed
            if old is not None and old.fs is fs:
                return old
            feed = _Feed(fs)
            feed.watch = fs.watch_documents(f"{ROOT}/", feed.notice)
            self._feed = feed
        if old is not None and old.watch is not None:
            old.watch.close()
        return feed

    def read(self, feed: _Feed, spaces: tuple[str, ...], group_id: str) -> GroupRecord:
        """The current record of a group, refreshed by this call when it changed."""

        record = feed.records.get(group_id)
        if record is not None and _current(feed, record, spaces, group_id):
            return record
        with feed.locked(group_id):
            record = feed.records.get(group_id)
            if record is not None and _current(feed, record, spaces, group_id):
                return record
            return self._refresh(feed, spaces, group_id, record)

    def rebuild(self, feed: _Feed, spaces: tuple[str, ...], group_id: str) -> GroupRecord:
        """Build the record from the whole documents, whatever the counters say."""

        with feed.locked(group_id):
            stamp = feed.stamp(spaces, group_id)
            return self._publish(feed, group_id, self._build(feed, spaces, group_id, stamp, "check", {}))

    def retire(self, feed: _Feed, listed: frozenset[str]) -> None:
        """Forget every group that is not in *listed*."""

        with feed.guard:
            known = {*feed.records, *feed.refreshing}
        for group_id in sorted(known - listed):
            with feed.locked(group_id):
                feed.records.pop(group_id, None)
            feed.drop(group_id)

    def _refresh(
        self, feed: _Feed, spaces: tuple[str, ...], group_id: str, old: GroupRecord | None
    ) -> GroupRecord:
        stamp = feed.stamp(spaces, group_id)
        known = {} if old is None else dict(zip(old.spaces, old.parts, strict=True))
        before = [known.get(space, _Part()) for space in spaces]
        reads = [
            _blocks(feed.fs, space, group_id, part.cursor) for space, part in zip(spaces, before, strict=True)
        ]
        whole = {space: read for space, read in zip(spaces, reads, strict=True) if read is not None and read.full}
        parsed = old is not None and old.parsed
        if parsed and whole:
            lapsed = any(
                part.cursor is not None and read is not None and read.full
                for part, read in zip(before, reads, strict=True)
            )
            record = self._build(feed, spaces, group_id, stamp, "cursor" if lapsed else "document", whole)
            return self._publish(feed, group_id, record)
        parts = tuple(
            _applied(part, read, group_id, parse=parsed) for part, read in zip(before, reads, strict=True)
        )
        if not parsed and _has_seat(parts):
            record = self._build(
                feed, spaces, group_id, stamp, "first-read" if old is None else "first-seat", whole
            )
            return self._publish(feed, group_id, record)
        same = old is not None and old.spaces == spaces and not any(
            part.present != then.present or part.pending != then.pending
            or (read is not None and bool(read.blocks or read.removed))
            for read, part, then in zip(reads, parts, before, strict=True)
        )
        read = old.read if same and old is not None else _merged(parts, None if old is None else old.read)
        return self._publish(feed, group_id, GroupRecord(spaces, stamp, parts, read, parsed))

    def _build(
        self, feed: _Feed, spaces: tuple[str, ...], group_id: str, stamp: _Stamp, reason: str,
        whole: Mapping[str, BlockRead],
    ) -> GroupRecord:
        parts = tuple(
            _applied(
                _Part(), whole[space] if space in whole else _blocks(feed.fs, space, group_id, None),
                group_id, parse=True,
            )
            for space in spaces
        )
        record = GroupRecord(spaces, stamp, parts, _merged(parts, None), parsed=True)
        if self._report is not None:
            self._report("info", "group.index_built", groupId=group_id, reason=reason)
        return record

    @staticmethod
    def _publish(feed: _Feed, group_id: str, record: GroupRecord) -> GroupRecord:
        if not _has_seat(record.parts):
            slim = tuple(replace(part, entries=None, overlays=EMPTY_OVERLAYS) for part in record.parts)
            record = replace(record, parts=slim, parsed=False)
        feed.records[group_id] = record
        return record


class GroupView:
    """The groups of one log over the spaces it had when the view was made."""

    def __init__(self, log: GroupLog, index: GroupIndex, fs: Any, spaces: tuple[str, ...]) -> None:
        self._log = log
        self._index = index
        self._fs = fs
        self._feed = index.feed(fs)
        self.spaces = spaces

    @property
    def incremental(self) -> bool:
        return self._feed is not None

    def groups(self) -> tuple[str, ...]:
        return self._log.listed(self._fs, self.spaces)

    def changed(self, mark: object | None) -> tuple[object | None, frozenset[str] | None]:
        """A new mark and the groups that changed since *mark*; None means any may have."""

        if self._feed is None:
            return None, None
        known = isinstance(mark, tuple) and mark[0] is self._feed and mark[1] == self.spaces
        sequence, found = self._feed.since(mark[2] if known and isinstance(mark, tuple) else -1)
        return (self._feed, self.spaces, sequence), found if known else None

    def read(self, group_id: str) -> GroupRecord:
        """The group's record; raises ``RecordUnavailable`` like ``GroupLog.read_status``."""

        if self._feed is None:
            read = self._log.read_status(group_id)
            return GroupRecord(self.spaces, (), (), read if has_seat(read) else None)
        return self._guarded(self._index.read, group_id)

    def rebuild(self, group_id: str) -> GroupRecord:
        return self._guarded(self._index.rebuild, group_id)

    def retire(self, listed: frozenset[str] | set[str] | tuple[str, ...]) -> None:
        """Forget the groups a listing of these spaces did not show."""

        if self._feed is not None:
            self._index.retire(self._feed, frozenset(listed))

    def is_current(self, group_id: str, record: GroupRecord) -> bool:
        """Whether nothing was committed to the group since *record* was read."""

        return self._feed is not None and _current(self._feed, record, self.spaces, group_id)

    def _guarded(self, call: Callable[..., GroupRecord], group_id: str) -> GroupRecord:
        try:
            return call(self._feed, self.spaces, group_id)
        except (RecordUnavailable, AssertionError):
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise record_failure(error) from error


def has_seat(read: GroupRead) -> bool:
    return any(row.system is not None and row.system.seat for row in read.entries)


def _current(feed: _Feed, record: GroupRecord, spaces: tuple[str, ...], group_id: str) -> bool:
    return record.spaces == spaces and record.stamp == feed.stamp(spaces, group_id)


def _blocks(fs: Any, space: str, group_id: str, cursor: object | None) -> BlockRead | None:
    """What changed in *space* since *cursor*; None when it does not hold the document."""

    try:
        read: BlockRead = fs.read_blocks_since(space, block_path(group_id), cursor)
        return read
    except StorageError as error:
        if error.code != "unknown-doc":
            raise
    return None


def _entry(group_id: str, key: str, line: str) -> GroupEntry | None:
    entry = GroupEntry.from_line(line)
    if entry is None or entry.entry_id != key or entry.conversation_id != group_id:
        return None
    return entry


def _applied(part: _Part, read: BlockRead | None, group_id: str, *, parse: bool) -> _Part:
    """*part* after *read*; it parses every block read, or only those that may be a seat."""

    if read is None:
        return _Part()
    if read.pending:
        return replace(part, present=True, pending=True)
    base = _Part() if read.full else part
    gone = read.removed | read.blocks.keys()
    found = {
        key: entry for key, line in read.blocks.items()
        if (parse or _SEAT in line or key.startswith(RESULT_PREFIX))
        and (entry := _entry(group_id, key, line)) is not None
    }
    seats = frozenset(key for key, entry in found.items() if entry.system is not None and entry.system.seat)
    results = {key: line for key, line in base.results.items() if key not in gone}
    results.update(
        (key, line) for key, line in read.blocks.items() if key.startswith(RESULT_PREFIX) and key not in found
    )
    entries, overlays = None, EMPTY_OVERLAYS
    if parse:
        kept = base.entries or {}
        entries = {**{key: entry for key, entry in kept.items() if key not in gone}, **found} if gone else kept
        overlays = _overlaid(base.overlays, read)
    return _Part(
        cursor=read.cursor, present=True, seats=(base.seats - gone) | seats,
        linked=_LINK in read.blocks or (base.linked and _LINK not in read.removed),
        entries=entries, overlays=overlays, results=results,
    )


def _overlaid(old: BlockOverlays, read: BlockRead) -> BlockOverlays:
    """*old* with the changed overlay blocks put in place of their earlier ones."""

    keys = {key for key in chain(read.blocks, read.removed) if key.startswith(_OVERLAY_PREFIXES)}
    if not keys:
        return old
    new = parse_block_overlays({key: read.blocks[key] for key in keys if key in read.blocks})

    def kept(rows: Mapping[str, Any], prefix: str) -> dict[str, Any]:
        return {name: row for name, row in rows.items() if prefix + name not in keys}

    return BlockOverlays(
        edits={**kept(old.edits, EDIT_KEY_PREFIX), **new.edits},
        publishes={**kept(old.publishes, PUBLISH_KEY_PREFIX), **new.publishes},
        publish_rights={**kept(old.publish_rights, PUBLISH_RIGHT_KEY_PREFIX), **new.publish_rights},
        initial={**kept(old.initial, EDIT_KEY_PREFIX), **new.initial},
    )


def _has_seat(parts: Sequence[_Part]) -> bool:
    """Whether the group is shared; a child conversation never is."""

    arrived = [part for part in parts if not part.pending]
    return any(part.seats for part in arrived) and not any(part.linked for part in arrived)


def _merged(parts: Sequence[_Part], old: GroupRead | None) -> GroupRead | None:
    """The union of the spaces as ``GroupLog`` reads it, or None without a seat."""

    arrived = [part for part in parts if not part.pending]
    results = _results(arrived)
    if not _has_seat(parts):
        return None
    entries = ordered(chain.from_iterable((part.entries or {}).values() for part in arrived))
    if not any(entry.system is not None and entry.system.seat for entry in entries):
        return None
    system = tuple(entry for entry in entries if entry.system is not None)
    if old is not None and system == tuple(entry for entry in old.entries if entry.system is not None):
        state = old.state
    else:
        state = fold_ordered(system)
    return GroupRead(
        entries, len(arrived) != len(parts), merge_overlays(part.overlays for part in arrived), state=state,
        member_results=results,
    )


def _results(arrived: Sequence[_Part]) -> tuple[tuple[str, str], ...]:
    """The member results of all homes; raises like the full read when two differ."""

    found: dict[str, str] = {}
    for part in arrived:
        for key, line in part.results.items():
            if found.setdefault(key.removeprefix(RESULT_PREFIX), line) != line:
                raise RecordUnavailable("conflicting-member-results")
    return tuple(sorted(found.items()))


__all__ = ["GroupIndex", "GroupRecord", "GroupView", "has_seat"]
