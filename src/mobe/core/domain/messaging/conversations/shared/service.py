# Decision record (#2636):
# - One implementation for private chats, groups and Agent conversations.  A
#   private conversation is named by its two ends, so an address and the caller
#   give its ID, and only the two ends may use it.  Group membership is not
#   checked yet: groups have no member list in this file until ``change``.
# - Saved means saved: a write returns after the entry is on disk.  Whatever
#   follows (the arrival index, the operation record) cannot turn it into a
#   failure; the index is then compared with the file at the next use.
# - The same operation ID with the same content is one write on one device.  The
#   key of an entry is derived from author, writing device and operation, so the
#   entry itself is the record of its operation, also after a crash, and two
#   devices that were offline never write the same key: a chosen ID used on both
#   gives two entries, and the merge keeps both.  ``done`` and ``mark`` leave no
#   such entry; theirs are in the ``operations`` table, and a mark carries its
#   latest ones in the file too (``entries``).
# - ``done`` saves the reader's progress in the file first (``progress``) and
#   moves the position in the index second; a crash between them repeats the
#   same step.  What an Agent started or was interrupted in, and which notices it
#   is done with, is read from the file only, so it holds after the index is lost.
#   What the file says is handled is not given again when only the position is
#   missing.
# - ``done`` settles the positions it names and nothing else.  Which messages a
#   reader got cannot be told from a place in the order: one before it may have
#   been recalled, left out by a limit or still in work.  All of those stay.
#   The operation covers the whole set, so a repeat names the same messages.
# - Accepted limit: when the file is saved and the record of the operation then
#   fails, the same ID used for other positions is not refused.  That call
#   records just what it asks for; a repeat of the first one changes nothing.
# - A position is given out by ``updates`` alone, also to a reader that settles a
#   message by its ID and asks for it with ``updates(id=...)``.  Its random part
#   cannot be guessed, and no other answer, error or log may contain one.  So a
#   known position was given out here, and ``done`` checks that it is one of this
#   reader's.  It does not prove that the reader has seen the text.
# - The start of a notice is kept in memory only (``_begun``), so one that was
#   started and not finished comes again after a restart: if the start were
#   saved, a restart before the Agent had the notice would lose it.  An Agent that
#   stopped may not have had it either, so only ``handled`` settles it.  When the
#   operation cannot be recorded the start is taken back.  A repeat of a known
#   operation after a restart starts it again.  A message is different: its start
#   is saved, as work must not be done twice.
# - ``updates`` holds no lock, as watchers call it during a write, and others may
#   settle a message meanwhile.  So ``_offers`` decides on one read of the
#   progress whether a message is started, settled or neither, and reads the
#   replies after it, as a reply is a write of its own.  ``_begun`` is read before
#   it: a notice leaves that set only when the progress says it is settled.
# - ``_update_of`` may say "settled" only when that is so.  ``_waiting`` misses a
#   message that is passed over between its two reads.  A second look finds it in
#   ``skipped``, which it leaves only when it is settled.
# - Not measured: ``updates`` reads the progress of a conversation again for each
#   ``_CHUNK`` messages.
# - Writes run one at a time (``_write``): the check of the operation, the number
#   of a message, the save and the record are one step.  The lock is held while
#   the store writes, and the store returns only after its notifications ran.
#   A watch callback may run on the store's thread or on the caller's thread and
#   may read; writing directly raises ``RuntimeError``, and handing a write to
#   another thread is fine only without waiting for it (waiting deadlocks).
# - Before the first write of a process, all conversations are compared with the
#   index so a lost index still rejects an operation ID reused in another
#   conversation and the next number of a message comes from the file.  From
#   then on the last number saved is remembered, so a failed index does not
#   stop writing; it moves only when a write is saved, so a failed one leaves
#   no gap.
# - ``_unproven`` names the conversations that may hold an operation the index
#   lacks: not readable while the index is being rebuilt, or saved to while the
#   index failed.  A write looks into those files for its operation ID, and is
#   refused as unavailable when one of them cannot be read.  So one unreadable
#   conversation stops all other writes only while the index is being rebuilt or
#   while that conversation is itself named here; with a complete index and no
#   name here it stops no other.  Accepted gap: the process ends after a save
#   whose record is missing, and that file is unreadable at the next start.
# - New content is told to watchers only after its arrival is recorded on disk
#   (``index``).  When recording fails, the next comparison records it (and
#   adopts any new operations of existing marks) and tells them then.  Whoever
#   records an entry or a new mark operation tells of it, so each is told once.
#   ``_untold`` keeps that debt when a comparison fails after recording, also
#   when another thread has compared the same file meanwhile: reads compare
#   without a common lock.  The debt ends with the process.  A watcher that
#   starts reads ``updates`` first, which returns those messages all the same.
# - An Agent address names a device.  Only the reader at that address has the
#   message to handle; the same Agent elsewhere just stores the conversation.
# - Transitional: a conversation may also be named by its old ``c.`` id, which
#   the page still uses.  Only this device can derive it (its authority is part
#   of it), so the arrival index keeps old id -> shared ID for the two ends of
#   every private message; a missing row is added when the file is compared.
#   ``_shared_id``, ``_link`` and ``old_ids`` go away once the page uses the
#   shared ID.  Neither the authority nor an old id is put into an error.
# - ``_lock`` is never held while the store writes: its notifications need it, on
#   another thread, before the write returns.
"""The conversation interface: nine verbs over conversation files."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from mobe.core.domain.messaging.conversations.ids import (
    DEFAULT_CONVERSATION_PREFIX,
    default_conversation_id,
    endpoint_key,
)
from mobe.core.domain.messaging.conversations.keys import direct_key
from mobe.core.domain.messaging.conversations.record.blocks import ENTRY_MAX_BYTES
from mobe.core.domain.messaging.conversations.record.contracts import (
    RecordUnavailable,
    conversation_attribution,
    conversation_cell_id,
    unknown_commit_state,
)
from mobe.core.domain.messaging.conversations.shared import entries as stored, progress
from mobe.core.domain.messaging.conversations.shared.entries import Edit, Entry, Message, State, Unknown
from mobe.core.domain.messaging.conversations.shared.failures import (
    InvalidContent,
    NotAllowed,
    NotFound,
    storage_failures,
)
from mobe.core.domain.messaging.conversations.shared.files import ConversationFiles, Placement
from mobe.core.domain.messaging.conversations.shared.index import ArrivalIndex, Arrived
from mobe.core.runtime.ports import StorageError
from mobe.kernel import is_group_id_segment, parse_agent_uri, parse_user_uri

PAGE_MAX = 500
_CHUNK = 200
_OLD_PREFIX = "c."


@dataclass(frozen=True, slots=True)
class Written:
    """A finished write.  ``saved``: on this device's disk, sent when the others connect."""

    id: str
    conversation: str
    state: str = "saved"


@dataclass(frozen=True, slots=True)
class Found:
    """One message with what it answers, its answers and its saved versions."""

    message: Message
    reply_to: Message | None
    replies: tuple[Message, ...]
    edits: tuple[Edit, ...]


@dataclass(frozen=True, slots=True)
class Update:
    """One message a reader is not done with; pass ``position`` to ``done``.

    ``started``: the Agent began it before.  Do not give it to the Agent again;
    after a restart either its work goes on or it is ended as interrupted.  A
    notice is started only until a restart; then it comes again with the same
    ``id`` and ``message.id``.
    With ``interrupted`` it is a message of the reader itself that an Agent
    started and did not finish: which Agent, and why.  ``id`` is then the lasting
    ID of this notice, else that of the message.
    """

    id: str
    message: Message
    position: str
    started: bool = False
    interrupted: State | None = None


class Watch:
    """A running notification; ``close`` ends it."""

    def __init__(self, stop: Callable[[Watch], None]) -> None:
        self._stop = stop

    def close(self) -> None:
        self._stop(self)


class Conversations:
    """Everything a feature can do with a conversation.

    A conversation is named by its ID or, for a private one, by the address of
    the other person or Agent.  Every write takes an ``operation`` ID chosen by
    the caller: repeating it on this device with the same content is the same
    write, and with other content it is refused.
    """

    def __init__(
        self, placement: Placement, index: ArrivalIndex, device: str, clock_ms: Callable[[], int],
        log: Callable[[str], None] | None = None, delivery: progress.Delivery | None = None,
    ) -> None:
        self._index = index
        self._delivery = delivery or progress.NothingKnown()
        self._log = log
        self._device = _nonempty(device, "device")
        self._clock_ms = clock_ms
        self._files = ConversationFiles(placement, self._changed)
        self._lock = threading.Lock()
        self._write = threading.Lock()
        self._telling = threading.local()
        self._numbers: dict[str, int] = {}
        self._changes: dict[str, int] = {}
        self._compared: dict[str, tuple[int, int]] = {}
        self._compared_all = False
        self._unproven: set[str] = set()
        self._untold: set[str] = set()
        self._begun: set[tuple[str, str, str]] = set()
        self._ends: dict[str, frozenset[str]] = {}
        self._links: set[tuple[str, str, str]] = set()
        self._watches: dict[Watch, Callable[[str], None]] = {}
        self._delivery.watch(self._tell)

    def send(
        self, sender: str, to: str, text: str, *, operation: str,
        reply_to: str | None = None, mentions: Iterable[str] = (),
    ) -> Written:
        """Add a message to a conversation; ``to`` is an address or a conversation ID."""

        with self._writing():
            name = self._name(sender, to)
            fields: dict[str, Any] = {"kind": stored.MESSAGE, "text": _nonempty(text, "text")}
            if not is_group_id_segment(name):
                fields["to"] = self._other_end(sender, to, name)
            if reply_to is not None:
                self._message(name, reply_to)
                fields["replyTo"] = reply_to
            if people := list(dict.fromkeys(mentions)):
                if not all(_is_address(person) for person in people):
                    raise InvalidContent("a mention must be the address of a person or an Agent")
                fields["mentions"] = people
            return self._add(sender, name, fields, operation)

    def edit(self, author: str, message: str, text: str, *, operation: str) -> Written:
        """Replace the text of the author's own message; every version is kept."""

        with self._writing():
            fields = {"kind": stored.EDIT, "target": message, "text": _nonempty(text, "text")}
            return self._change_own(author, message, fields, operation)

    def recall(self, author: str, message: str, *, operation: str, recalled: bool = True) -> Written:
        """Take back the author's own message, or with ``recalled=False`` restore it."""

        with self._writing():
            fields = {"kind": stored.RECALL, "target": message, "recalled": bool(recalled)}
            return self._change_own(author, message, fields, operation)

    def mark(self, person: str, message: str, label: str, on: bool = True, *, operation: str) -> Written:
        """Set or clear a like or label of this person on a message."""

        with self._writing():
            name, entry = self._reach(person, message)
            key = stored.entry_key(stored.MARK, endpoint_key(person), entry.key, _nonempty(label, "label"))
            before = self._entries(name, (key,)).get(key)
            earlier: list[str] = []
            if before is not None and before.kind == stored.MARK:
                self._index.adopt(name, before)
                earlier = before.fields["operations"]
            said = stored.token("mark", name, entry.key, label, str(bool(on)))
            if not self._known(person, operation, said, name):
                self._put(name, key, {
                    "kind": stored.MARK, "target": entry.key, "label": label, "on": bool(on),
                    "operations": [
                        *earlier, f"{self._operation_id(person, operation)}.{said}",
                    ][-stored.MARK_OPERATIONS:],
                    "by": person, "at": self._after(before),
                }, replace=True)
            return Written(entry.key, name)

    def history(
        self, reader: str, conversation: str, *,
        before: str | None = None, after: str | None = None, limit: int = 50,
    ) -> tuple[Message | Unknown, ...]:
        """One page, oldest first: the newest, or those before or after a message.

        ``after=""`` starts at the first message.
        """

        with storage_failures():
            name = self._name(reader, conversation)
            if before is not None and after is not None:
                raise InvalidContent("give before or after, not both")
            if not self._compare(name):
                raise NotFound("no such conversation")
            keys = self._index.page(name, before=before, after=after, limit=_limit(limit))
            if keys is None:
                raise NotFound("no such message")
            return tuple(self._folded(name, keys))

    def find(self, reader: str, id: str) -> Found:
        """One message by its ID, or by an operation ID the reader used for it on this device.

        That is the ID of a ``send``, ``edit``, ``recall`` or ``mark``.  A
        ``done`` belongs to a position, not to a message: its ID is not found.
        """

        with storage_failures():
            try:
                name, entry = self._reach(reader, id)
            except NotFound:
                marked = self._index.operation(self._operation_id(reader, id))
                name, entry = self._reach(reader, (marked and marked[1]) or self._own_key(reader, id))
            replies = self._index.replies(name, entry.key)
            keys = [entry.key, *replies, *([entry.target] if entry.target else [])]
            shown = {item.id: item for item in self._folded(name, keys) if isinstance(item, Message)}
            message = shown[entry.key]
            edits = stored.by_author(entry, self._overlays(name, [entry.key]), stored.EDIT)
            versions = [Edit(item.fields["text"], item.at) for item in (entry, *edits)]
            return Found(
                message=message,
                reply_to=shown.get(entry.target) if entry.target else None,
                replies=tuple(shown[key] for key in replies if key in shown),
                edits=tuple(versions) if edits and not message.recalled else (),
            )

    def updates(
        self, reader: str, conversation: str | None = None, *, limit: int = 50, started: bool = True,
        id: str | None = None,
    ) -> tuple[Update, ...]:
        """What this person or Agent has not processed, in the order it arrived here.

        Own and recalled messages do not count, nor do those the reader has
        replied to; in a group an Agent gets only the messages that mention it.
        Each is on record here before it is returned and is returned until
        ``done`` is called with its position, after the work.
        One the reader has started is still returned, with ``started``, so that
        it can be ended after a restart: the caller must not give it to the
        Agent.  That holds for one recalled meanwhile, too.  ``started=False``
        leaves these out before counting to ``limit``.  One it was interrupted
        in is not returned.  An Agent also gets each interruption of a message
        it sent, until it is done with that notice; one it started is returned
        with ``started`` until the next restart and without it after that.
        ``id`` asks for the one with this ID, in any conversation, and no other
        argument then counts: nothing is returned once the reader is done with
        it.  NotFound: no message or notice for this reader, or one recalled
        before the reader started it.
        """

        with storage_failures():
            if id is not None:
                return self._update_of(reader, _nonempty(id, "message"))
            name = None if conversation is None else self._name(reader, conversation)
            for each in self._files.names() if name is None else (name,):
                self._compare(each)
            waiting = self._waiting(reader, name)
            found: list[Update] = []
            wanted = _limit(limit)
            for start in range(0, len(waiting), _CHUNK):
                part = waiting[start:start + _CHUNK]
                offers: dict[str, Update | None] = {}
                for file in dict.fromkeys(item.file for item in part):
                    offers.update(self._offers(reader, file, [item for item in part if item.file == file]))
                found += [
                    offer for item in part
                    if (offer := offers.get(item.position)) and (started or not offer.started)
                ]
                if len(found) >= wanted:
                    break
            return tuple(found[:wanted])

    def _update_of(self, reader: str, id: str) -> tuple[Update, ...]:
        for each in self._files.names():
            self._compare(each)
        name = self._index.locate(id)
        item = None if name is None else self._index.arrival(name, id)
        if item is None or not self._concerns(reader, item):
            raise NotFound("no such message for this reader")
        if not any(item in self._waiting(reader, item.file) for _ in range(2)):
            return ()
        for update in self._offers(reader, item.file, [item]).values():
            if update is None:
                raise NotFound("no such message for this reader")
            return (update,)
        return ()

    def done(
        self, reader: str, positions: str | Iterable[str], *, operation: str, state: str = progress.HANDLED,
        reason: str | None = None,
    ) -> Written:
        """The reader has processed what is at these positions, and nothing else.

        One position or several of one conversation, at most ``PAGE_MAX``, all
        from this reader's ``updates``; their order does not matter and a
        repeated one counts once.  None at all, or positions of different
        conversations, are InvalidContent.  If one was not given to this reader,
        nothing is changed: NotFound.  That is also the answer to every position
        given out before the local index was lost; read ``updates`` again then.
        One the reader is done with already is no error and changes nothing.

        With ``state="working"`` an Agent starts the one message at this
        position; call it before the Agent gets the message.  The start of a
        notice is forgotten at a restart.  With
        ``state="interrupted"`` it did not finish that message: ``reason`` is
        agent-stopped, agent-failed or mobe-restarted, and the message is not
        given to it again.  A started notice is not settled by that: it stays
        started and so comes again after a restart, and nobody is told of it.
        Both change nothing when the message is settled.
        The answer names the message that arrived last.
        """

        with self._writing():
            progress.check_step(reader, state, reason)
            named = sorted({
                _nonempty(each, "position") for each in ((positions,) if isinstance(positions, str) else positions)
            })
            if not 0 < len(named) <= (PAGE_MAX if state == progress.HANDLED else 1):
                raise InvalidContent("too many positions, or none")
            said = stored.token("done", state, reason or "", *named)
            known = self._known(reader, operation, said)
            items = [item for each in named if (item := self._index.given(each)) and self._concerns(reader, item)]
            if len(items) < len(named):
                raise NotFound("this device did not give out that position to this reader")
            if len({item.file for item in items}) > 1:
                raise InvalidContent("the positions belong to different conversations")
            last = max(items, key=lambda item: item.seq)
            id = self._operation_id(reader, operation)
            if last.notice and state == progress.WORKING:
                self._begin(reader, last, None if known else (id, said))
            elif not known:
                if state == progress.HANDLED:
                    self._settle(reader, last.file, items, last.seq)
                    self._index.advance(reader, last.seq, id, said)
                else:
                    self._step(reader, last.file, last, state, reason)
                    self._index.keep(id, said)
            return Written(last.key, last.file)

    def _waiting(self, reader: str, name: str | None) -> list[Arrived]:
        """What this reader is not done with, by the index and by its own progress in the files."""

        files = self._index.files_of(progress.progress_key(reader, self._device)) if name is None else [name]
        own = {file: self._own_progress(reader, file)[1] for file in files}
        skipped = {file: fields["skipped"] for file, fields in own.items()}
        return [
            item for item in self._index.waiting(reader, name, skipped)
            if self._concerns(reader, item) and not self._recorded(item, own.get(item.file))
        ]

    def _recorded(self, item: Arrived, own: dict[str, Any] | None) -> bool:
        """Whether the file says that this reader is done with it, whatever the position says."""

        if own is None:
            return False
        if item.notice:
            return item.notice in own["told"]
        if item.key in own["apart"] or item.key in own["interrupted"]:
            return True
        return item.n <= own["handled"].get(item.writer, 0) and item.key not in own["skipped"] and (
            not self._index.repeated(item.file, item.writer, item.n))

    def _offers(self, reader: str, name: str, items: list[Arrived]) -> dict[str, Update | None]:
        """The updates for arrivals of one conversation, by position.

        One that is settled by now is left out; None stands for one that is
        recalled or cannot be read.
        """

        key = progress.progress_key(reader, self._device)
        with self._lock:
            begun = set(self._begun)
        entries = self._progress(name, key)
        mine = progress.by_reader(entries).get(stored.reader_key(reader), [])
        own = next((each.fields for each in mine if each.key == key), None)
        notices = progress.interruptions(entries)
        keys = [item.key for item in items]
        shown = {each.id: each for each in self._folded(name, keys, entries) if isinstance(each, Message)}
        replied = {message for message, author in self._index.repliers(name, keys) if author == endpoint_key(reader)}
        found: dict[str, Update | None] = {}
        for item in items:
            message, offer = shown.get(item.key), None
            if self._recorded(item, own):
                continue
            if item.notice:
                if any(item.notice in each.fields["told"] for each in mine):
                    continue
                if message and item.notice in notices:
                    offer = Update(item.notice, message, item.position, _begun_key(reader, item) in begun,
                                   notices[item.notice])
            else:
                if item.key in replied or any(item.key in each.fields["interrupted"] for each in mine):
                    continue
                started = any(item.key in each.fields["working"] for each in mine)
                if message and (started or not message.recalled):
                    offer = Update(item.key, message, item.position, started)
            found[item.position] = offer
        return found

    def _settle(self, reader: str, name: str, items: list[Arrived], last: int) -> None:
        """Save in the file that the reader is done with these; its position will be ``last`` or later."""

        key, before = self._own_progress(reader, name)
        named = [item.key for item in items if not item.notice]
        passed = [item.key for item in self._waiting(reader, name) if not item.notice and item.seq <= last]
        handled = self._index.numbers(name, before["handled"], self._index.reach(reader, name, last))
        self._save_progress(name, key, before, {
            **before, "handled": handled,
            "working": [each for each in before["working"] if each not in named],
            "told": list(dict.fromkeys([*before["told"], *(item.notice for item in items if item.notice)])),
            "skipped": [each for each in dict.fromkeys([*before["skipped"], *passed]) if each not in named],
            "apart": self._index.uncounted(name, dict.fromkeys([*before["apart"], *named]), handled),
        })
        with self._lock:
            self._begun.difference_update(_begun_key(reader, item) for item in items)

    def _begin(self, reader: str, item: Arrived, record: tuple[str, str] | None) -> None:
        """Remember until a restart that an Agent started a notice; ``record`` is a new operation."""

        key = _begun_key(reader, item)
        with self._lock:
            new = key not in self._begun
        new = new and item in self._waiting(reader, item.file)
        if new:
            with self._lock:
                self._begun.add(key)
        try:
            if record:
                self._index.keep(*record)
        except BaseException:
            if new:
                with self._lock:
                    self._begun.discard(key)
            raise
        if new:
            self._tell(item.file)

    def _step(self, reader: str, name: str, item: Arrived, state: str, reason: str | None) -> None:
        """Save in the file that an Agent started or was interrupted in a message; nothing for a notice."""

        if item.notice:
            with self._lock:
                started = _begun_key(reader, item) in self._begun
            if not started and item in self._waiting(reader, name):
                raise InvalidContent("only a notice that was started can be interrupted")
            return
        mine = progress.by_reader(self._progress(name)).get(stored.reader_key(reader), [])
        stopped = any(item.key in each.fields["interrupted"] for each in mine)
        if stopped or item not in self._waiting(reader, name):
            return
        started = any(item.key in each.fields["working"] for each in mine)
        if state == progress.INTERRUPTED and not started:
            raise InvalidContent("only a message that was started can be interrupted")
        key, before = self._own_progress(reader, name)
        if state == progress.INTERRUPTED or not started:
            self._save_progress(name, key, before, progress.after_step(before, item.key, state, reason))

    def _own_progress(self, reader: str, name: str) -> tuple[str, dict[str, Any]]:
        """The key and value of the progress this device keeps for the reader."""

        key = progress.progress_key(reader, self._device)
        there = self._entries(name, (key,)).get(key)
        return key, dict(there.fields) if there and there.kind == stored.PROGRESS else progress.blank(reader)

    def _save_progress(self, name: str, key: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        if after != before:
            self._put(name, key, after, replace=True)

    def _progress(self, name: str, *more: str) -> list[Entry]:
        """The progress of every reader, from all devices; ``more`` keys may be missing in the index."""

        found = self._entries(name, {*self._index.progress(name), *more}).values()
        return [item for item in found if item.kind == stored.PROGRESS]

    def watch(self, callback: Callable[[str], None]) -> Watch:
        """Call back with the conversation ID after each recorded change.

        The callback may run on the store's thread or on the caller's thread and
        must return quickly.  It may read; writing directly raises RuntimeError.
        It may hand a write to another thread, but must not wait for that write
        to finish, which deadlocks.  A callback that fails is logged and does
        not stop the others.
        """

        with storage_failures():
            self._files.names()
        watch = Watch(lambda closing: self._watches.pop(closing, None))
        self._watches[watch] = callback
        return watch

    def _name(self, caller: str, to: str) -> str:
        """The ID of the conversation, for a caller who takes part in it."""

        _nonempty(caller, "caller")
        if is_group_id_segment(_nonempty(to, "conversation")):
            return to
        if _is_address(to):
            return default_conversation_id(endpoint_key(caller), endpoint_key(to))
        if to.startswith(_OLD_PREFIX):
            to = self._shared_id(to)
        if not to.startswith(DEFAULT_CONVERSATION_PREFIX) or not self._members(to):
            raise NotFound("no such conversation")
        if endpoint_key(caller) not in self._members(to):
            raise NotAllowed("not a member of this conversation")
        return to

    def _shared_id(self, old: str) -> str:
        """The conversation an old ``c.`` id stands for."""

        if (name := self._index.linked(old)) is None:
            for each in self._files.names():
                self._compare(each)
            name = self._index.linked(old)
        if name is None:
            raise NotFound("no such conversation")
        return name

    def _link(self, name: str, ends: Iterable[tuple[str, str | None]]) -> None:
        """Keep the old ``c.`` id of each pair of ends; a failure is made up at the next comparison."""

        try:
            for author, peer in dict.fromkeys(ends):
                if peer is None or (name, author, peer) in self._links or not _is_pair(name, author, peer):
                    continue
                key = direct_key(author, peer)
                if thread := conversation_attribution(None if key is None else key.id, author, peer):
                    self._index.link(conversation_cell_id(self._files.authority(), thread, name), name)
                self._links.add((name, author, peer))
        except (OSError, sqlite3.Error, RecordUnavailable, StorageError):
            self._stale(name)

    def _members(self, name: str) -> frozenset[str]:
        """The two ends of a private conversation; its ID proves them."""

        if name not in self._ends and self._compare(name):
            for author, peer in self._index.ends(name):
                if _is_pair(name, author, peer):
                    self._ends[name] = frozenset((endpoint_key(author), endpoint_key(peer)))
                    break
        return self._ends.get(name, frozenset())

    def _other_end(self, sender: str, to: str, name: str) -> str:
        if _is_address(to):
            return to
        for author, peer in self._index.ends(name):
            if _is_pair(name, author, peer):
                return author if stored.same_person(peer, sender) else peer
        raise NotFound("no such conversation")

    def _concerns(self, reader: str, item: Arrived) -> bool:
        """Whether a message or notice is for this reader to handle, on this device."""

        agent = parse_agent_uri(reader) is not None
        if item.notice:
            return agent and stored.same_reader(item.sender, reader)
        if stored.same_person(item.sender, reader):
            return False
        if is_group_id_segment(item.file):
            return not agent or any(stored.same_reader(reader, person) for person in item.mentions)
        return _is_pair(item.file, item.sender, reader) and (
            not agent or (item.to is not None and stored.same_reader(reader, item.to))
        )

    def _reach(self, person: str, key: str) -> tuple[str, Entry]:
        """The message an entry key belongs to, for a member of its conversation."""

        name = self._index.locate(_nonempty(key, "message"))
        if name is None:
            for each in self._files.names():
                self._compare(each)
            name = self._index.locate(key)
        if name is None:
            raise NotFound("no such message")
        self._compare(name)
        self._name(person, name)
        entry = self._entries(name, (key,)).get(key)
        if entry is not None and entry.kind in stored.OVERLAYS and entry.target:
            key = entry.target
        return name, self._message(name, key)

    def _message(self, name: str, key: str) -> Entry:
        entry = self._entries(name, (key,)).get(key)
        if entry is None or entry.kind != stored.MESSAGE:
            raise NotFound("no such message")
        return entry

    def _entries(self, name: str, keys: Iterable[str]) -> dict[str, Entry]:
        return {key: stored.decode(key, raw) for key, raw in self._files.read(name, keys).items()}

    def _overlays(self, name: str, messages: list[str]) -> list[Entry]:
        return list(self._entries(name, self._index.overlays(name, messages)).values())

    def _folded(
        self, name: str, keys: list[str], reading: list[Entry] | None = None
    ) -> Iterator[Message | Unknown]:
        """The messages with these keys; ``reading`` is the progress when the caller has read it."""

        entries = self._entries(name, keys)
        changes: dict[str, list[Entry]] = {}
        reading = progress.by_reader(self._progress(name) if reading is None else reading)
        answered = self._index.repliers(name, keys)
        for item in self._overlays(name, keys):
            if item.target is not None:
                changes.setdefault(item.target, []).append(item)
        for key in dict.fromkeys(keys):
            if (entry := entries.get(key)) is None:
                continue
            if entry.kind == stored.MESSAGE:
                yield replace(stored.fold(entry, name, changes.get(key, [])), states=progress.states(
                    entry, name, reading, answered, self._device, self._delivery))
            else:
                yield stored.unknown(entry, name)

    def _change_own(self, author: str, message: str, fields: dict[str, Any], operation: str) -> Written:
        name, entry = self._reach(author, message)
        if entry.key != message:
            raise NotFound("no such message")
        if not stored.same_person(entry.by, author):
            raise NotAllowed("only the author may change a message")
        earlier = stored.by_author(entry, self._overlays(name, [message]), fields["kind"])
        self._add(author, name, fields, operation, last=(earlier or [entry])[-1])
        return Written(message, name)

    def _add(
        self, by: str, name: str, fields: dict[str, Any], operation: str, *, last: Entry | None = None
    ) -> Written:
        """Save one new entry under the key of its author and operation."""

        key = self._own_key(by, _nonempty(operation, "operation"))
        self._prove_unused(by, operation, name)
        if self._index.operation(self._operation_id(by, operation)) or self._index.locate(key) not in (None, name):
            raise InvalidContent("the operation ID was used for other content")
        fields = {**fields, "by": by, "at": self._after(last)}
        if fields["kind"] == stored.MESSAGE:
            fields["writer"] = stored.token("writer", self._device, name)
        if (there := self._entries(name, (key,)).get(key)) is not None:
            if not stored.same_content(there.fields, fields):
                raise InvalidContent("the operation ID was used for other content")
            return Written(key, name)
        if fields["kind"] == stored.MESSAGE:
            fields["n"] = self._last_number(name, fields["writer"]) + 1
        if self._put(name, key, fields) and fields["kind"] == stored.MESSAGE:
            self._numbers[name] = fields["n"]
        return Written(key, name)

    def _last_number(self, name: str, writer: str) -> int:
        """The number of this device's last message in the file, 0 before the first."""

        if name not in self._numbers:
            self._compare(name)
        return max(self._numbers.get(name, 0), self._index.last_number(name, writer))

    def _put(self, name: str, key: str, fields: dict[str, Any], *, replace: bool = False) -> bool:
        """Save one entry; False when this device had saved the same before."""

        value = stored.encode(fields)
        try:
            size = len(value.encode())
        except UnicodeEncodeError as error:
            raise InvalidContent("the content is not valid text") from error
        if size > ENTRY_MAX_BYTES:
            raise InvalidContent("the content is too long")
        try:
            self._files.put(name, key, value, replace=replace)
        except StorageError as error:
            if error.details.get("reason") != "entry-exists":
                self._numbers.pop(name, None)
                self._stale(name, unproven=unknown_commit_state(error) is not None)
                raise
            there = self._entries(name, (key,)).get(key)
            if there is None or not stored.same_content(there.fields, fields):
                raise InvalidContent("the operation ID was used for other content") from error
            return False
        if self._arrived(name, {key: value}):
            self._tell(name)
        return True

    def _after(self, last: Entry | None) -> int:
        """Now, or just after the entry this one follows when its clock was ahead."""

        now = self._clock_ms()
        return now if last is None else min(max(now, last.at + 1), stored.MAX_AT - 1)

    def _own_key(self, by: str, operation: str) -> str:
        return stored.entry_key(stored.OWN, endpoint_key(by), self._device, operation)

    def _operation_id(self, by: str, operation: str) -> str:
        """The record name of a ``done`` or ``mark`` of this device."""

        return stored.token("operation", endpoint_key(by), self._device, operation)

    def _prove_unused(self, by: str, operation: str, name: str | None) -> None:
        """Refuse an operation of another conversation that the index may not know."""

        for other in tuple(self._unproven - {name}):
            try:
                self._compare(other)
                continue
            except sqlite3.Error:
                own, digest = self._own_key(by, operation), self._operation_id(by, operation)
            keys = self._files.keys(other)
            marks = self._entries(other, [key for key in keys if key.startswith(f"{stored.MARK}.")]).values()
            if own in keys or any(
                item.partition(".")[0] == digest
                for entry in marks if entry.kind == stored.MARK for item in entry.fields["operations"]
            ):
                raise InvalidContent("the operation ID was used for other content")

    def _known(self, by: str, operation: str, said: str, name: str | None = None) -> bool:
        """Whether a ``done`` or ``mark`` is finished; other content under its ID is refused."""

        self._prove_unused(by, _nonempty(operation, "operation"), name)
        earlier = self._index.operation(self._operation_id(by, operation))
        if self._index.locate(self._own_key(by, operation)) is not None or (earlier and earlier[0] != said):
            raise InvalidContent("the operation ID was used for other content")
        return earlier is not None

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """One write at a time, from the check of its operation to its record."""

        if getattr(self._telling, "depth", 0):
            raise RuntimeError("a watch callback must not write to a conversation")
        with self._write, storage_failures():
            if not self._compared_all:
                self._compare_all()
            yield

    def _compare_all(self) -> None:
        """Compare every conversation once; one that fails does not stop the others."""

        complete = self._index.complete()
        failed = False
        for name in self._files.names():
            try:
                self._compare(name)
            except (OSError, sqlite3.Error, RecordUnavailable, StorageError):
                failed = True
                if not complete:
                    self._unproven.add(name)
        self._compared_all = complete or not failed
        if not complete and not failed:
            self._index.set_complete()

    def _compare(self, name: str) -> bool:
        """Record every entry of the file; looks at all keys once, at values only when new.

        A different store or set of homes since the last compare compares again,
        with the homes version taken before the entries are read.
        """

        homes = self._files.homes()
        change = self._changes.get(name, 0)
        snapshot = (change, homes)
        if self._compared.get(name) == snapshot and name not in self._untold:
            return True
        keys = self._files.keys(name)
        missing = self._index.missing(name, keys)
        if missing and self._index.add(name, self._entries(name, missing).values()):
            self._untold.add(name)
        missing_set = set(missing)
        replaced = tuple(f"{kind}." for kind in (stored.MARK, stored.PROGRESS))
        known = [key for key in keys if key.startswith(replaced) and key not in missing_set]
        if known:
            for entry in self._entries(name, known).values():
                if entry.kind in (stored.MARK, stored.PROGRESS) and self._index.adopt(name, entry):
                    self._untold.add(name)
        self._link(name, self._index.ends(name))
        with self._lock:
            if keys:
                self._compared[name] = snapshot
            if self._changes.get(name, 0) == change:
                self._unproven.discard(name)
            untold = name in self._untold
            self._untold.discard(name)
        if untold:
            self._tell(name)
        return bool(keys)

    def _arrived(self, name: str, values: Mapping[str, str]) -> list[str]:
        """Record saved entries, return the new ones; when it fails the next comparison does it."""

        entries = [stored.decode(key, raw) for key, raw in values.items()]
        try:
            added = self._index.add(name, entries)
        except sqlite3.Error:
            self._stale(name, unproven=True)
            return []
        self._link(name, [(entry.by, entry.fields.get("to")) for entry in entries if entry.kind == stored.MESSAGE])
        return added

    def _stale(self, name: str, *, unproven: bool = False) -> None:
        with self._lock:
            self._changes[name] = self._changes.get(name, 0) + 1
            if unproven:
                self._unproven.add(name)

    def _changed(self, name: str, keys: tuple[str, ...] | None) -> None:
        """The store saved entries, from here or from another device."""

        try:
            if keys is None:
                self._stale(name)
                self._compare(name)
            elif self._arrived(name, self._files.read(name, keys)):
                self._tell(name)
        except Exception:
            self._stale(name)

    def _tell(self, name: str) -> None:
        self._telling.depth = getattr(self._telling, "depth", 0) + 1
        try:
            for callback in tuple(self._watches.values()):
                try:
                    callback(name)
                except Exception as error:
                    self._report(type(error).__name__)
        finally:
            self._telling.depth -= 1

    def _report(self, failure: str) -> None:
        """Log the type of a failed callback's error, never what it says."""

        if self._log is not None:
            try:
                self._log(failure)
            except Exception:
                return


def _is_pair(name: str, first: str, second: str) -> bool:
    return default_conversation_id(endpoint_key(first), endpoint_key(second)) == name


def _is_address(value: str) -> bool:
    return parse_agent_uri(value) is not None or parse_user_uri(value) is not None


def _begun_key(reader: str, item: Arrived) -> tuple[str, str, str]:
    return stored.reader_key(reader), item.file, item.notice or ""


def _nonempty(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidContent(f"{what} must not be empty")
    return value


def _limit(value: int) -> int:
    return max(1, min(int(value), PAGE_MAX))


def open_conversations(
    placement: Placement, database: Path, *, device: str, clock_ms: Callable[[], int] | None = None,
    log: Callable[[str], None] | None = None, delivery: progress.Delivery | None = None,
) -> tuple[Conversations, Callable[[], None]]:
    """The conversations of this device and the function that closes them.

    For the daemon's composition only, which keeps the second value.  ``device``
    is this device's lasting ID, the same after a restart or a restored backup.
    ``log`` gets the error type of a watch callback that fails.  ``delivery``
    answers what only the transport knows; without it such states stay unknown.
    """

    with storage_failures():
        index = ArrivalIndex(database)
    conversations = Conversations(
        placement, index, device, clock_ms or (lambda: time.time_ns() // 1_000_000), log, delivery
    )

    def close() -> None:
        conversations._files.close()
        index.close()

    return conversations, close
