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
#   such entry; theirs are in the ``operations`` table.
# - New content is told to watchers only after its arrival is recorded on disk
#   (``index``).  When recording fails, the next comparison records it and tells
#   them then.
# - An Agent address names a device.  Only the reader at that address has the
#   message to handle; the same Agent elsewhere just stores the conversation.
# - Transitional: a conversation may also be named by its old ``c.`` id, which
#   the page still uses.  Only this device can derive it (its authority is part
#   of it), so the arrival index keeps old id -> shared ID for the two ends of
#   every private message; a missing row is added when the file is compared.
#   ``_shared_id``, ``_link`` and ``old_ids`` go away once the page uses the
#   shared ID.  Neither the authority nor an old id is put into an error.
# - No lock is held while the store writes: its notifications come back on
#   another thread before the write returns.
"""The conversation interface: nine verbs over conversation files."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
import hashlib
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
)
from mobe.core.domain.messaging.conversations.shared import entries as stored
from mobe.core.domain.messaging.conversations.shared.entries import Edit, Entry, Message, Unknown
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
    """One message a reader has not processed; pass ``position`` to ``done``."""

    message: Message
    position: str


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
        self, placement: Placement, index: ArrivalIndex, device: str, clock_ms: Callable[[], int]
    ) -> None:
        self._index = index
        self._device = _nonempty(device, "device")
        self._clock_ms = clock_ms
        self._files = ConversationFiles(placement, self._changed)
        self._lock = threading.Lock()
        self._changes: dict[str, int] = {}
        self._compared: dict[str, int] = {}
        self._ends: dict[str, frozenset[str]] = {}
        self._links: set[tuple[str, str, str]] = set()
        self._watches: dict[Watch, Callable[[str], None]] = {}

    def send(
        self, sender: str, to: str, text: str, *, operation: str,
        reply_to: str | None = None, mentions: Iterable[str] = (),
    ) -> Written:
        """Add a message to a conversation; ``to`` is an address or a conversation ID."""

        with storage_failures():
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

        with storage_failures():
            fields = {"kind": stored.EDIT, "target": message, "text": _nonempty(text, "text")}
            return self._change_own(author, message, fields, operation)

    def recall(self, author: str, message: str, *, operation: str, recalled: bool = True) -> Written:
        """Take back the author's own message, or with ``recalled=False`` restore it."""

        with storage_failures():
            fields = {"kind": stored.RECALL, "target": message, "recalled": bool(recalled)}
            return self._change_own(author, message, fields, operation)

    def mark(self, person: str, message: str, label: str, on: bool = True, *, operation: str) -> Written:
        """Set or clear a like or label of this person on a message."""

        with storage_failures():
            name, entry = self._reach(person, message)
            who, _ = endpoint_key(person), _nonempty(label, "label")
            key = stored.entry_key(stored.MARK, who, entry.key, label)
            fields = {
                "kind": stored.MARK, "target": entry.key, "label": label, "on": bool(on), "operation": operation,
            }
            known, content = self._operation(person, name, fields, operation)
            before = None if known else self._entries(name, (key,)).get(key)
            if before is not None and before.kind == stored.MARK:
                known = self._keep_mark_operation(person, name, before, operation, content)
            if not known:
                self._put(name, key, {**fields, "by": person, "at": self._after(before)}, replace=True)
                self._remember(self._scope(person, operation), content)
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
        """One message by its ID, or by the operation ID the reader sent or changed it with here."""

        with storage_failures():
            try:
                name, entry = self._reach(reader, id)
            except NotFound:
                name, entry = self._reach(reader, self._own_key(reader, id))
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

    def updates(self, reader: str, conversation: str | None = None, *, limit: int = 50) -> tuple[Update, ...]:
        """What this person or Agent has not processed, in the order it arrived here.

        Own and recalled messages do not count, nor do those the reader has
        replied to; in a group an Agent gets only the messages that mention it.
        Each is on record here before it is returned and is returned until
        ``done`` is called with its position or a later one, after the work.
        """

        with storage_failures():
            name = None if conversation is None else self._name(reader, conversation)
            for each in self._files.names() if name is None else (name,):
                self._compare(each)
            waiting = [item for item in self._index.unprocessed(reader, name) if self._concerns(reader, item)]
            found: list[Update] = []
            wanted = _limit(limit)
            for start in range(0, len(waiting), _CHUNK):
                part = waiting[start:start + _CHUNK]
                shown = {
                    (file, message.id): message
                    for file in dict.fromkeys(item.file for item in part)
                    for message in self._folded(file, [item.key for item in part if item.file == file])
                    if isinstance(message, Message) and not message.recalled
                }
                found += [
                    Update(shown[item.file, item.key], item.position)
                    for item in part if (item.file, item.key) in shown
                ]
                if len(found) >= wanted:
                    break
            return tuple(found[:wanted])

    def done(self, reader: str, position: str, *, operation: str) -> Written:
        """The reader has processed its conversation up to this position; it never moves back."""

        with storage_failures():
            fields = {"kind": "done", "position": _nonempty(position, "position")}
            known, content = self._operation(reader, "", fields, operation)
            place = self._index.place(position)
            if place is None:
                raise NotFound("this device did not give out that position")
            name, key = place
            if not known:
                self._name(reader, name)
                self._index.advance(reader, position, self._scope(reader, operation), content)
            return Written(key, name)

    def watch(self, callback: Callable[[str], None]) -> Watch:
        """Call back with the conversation ID after each recorded change.

        The callback runs on the store's thread and must return quickly.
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
        """Whether a message of someone else is for this reader to handle, on this device."""

        agent = parse_agent_uri(reader) is not None
        if is_group_id_segment(item.file):
            return not agent or any(_same_address(reader, person) for person in item.mentions)
        return _is_pair(item.file, item.sender, reader) and (
            not agent or (item.to is not None and _same_address(reader, item.to))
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

    def _folded(self, name: str, keys: list[str]) -> Iterator[Message | Unknown]:
        entries = self._entries(name, keys)
        changes: dict[str, list[Entry]] = {}
        for item in self._overlays(name, keys):
            if item.target is not None:
                changes.setdefault(item.target, []).append(item)
        for key in dict.fromkeys(keys):
            if (entry := entries.get(key)) is None:
                continue
            if entry.kind == stored.MESSAGE:
                yield stored.fold(entry, name, changes.get(key, []))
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

    def _keep_mark_operation(
        self, person: str, name: str, before: Entry, operation: str, content: str
    ) -> bool:
        """Record the operation a mark was last set with; True when it is this one."""

        fields = {field: value for field, value in before.fields.items() if field not in ("at", "by")}
        previous = fields.get("operation")
        if not isinstance(previous, str):
            return False
        scope, earlier = self._fingerprint(person, name, fields, previous)
        if previous == operation and earlier != content:
            raise InvalidContent("the operation ID was used for other content")
        self._index.remember(scope, earlier)
        return previous == operation

    def _add(
        self, by: str, name: str, fields: dict[str, Any], operation: str, *, last: Entry | None = None
    ) -> Written:
        """Save one new entry under the key of its author and operation."""

        key = self._own_key(by, _nonempty(operation, "operation"))
        if self._index.operation(self._scope(by, operation)) or self._index.locate(key) not in (None, name):
            raise InvalidContent("the operation ID was used for other content")
        self._put(name, key, {**fields, "by": by, "at": self._after(last)})
        return Written(key, name)

    def _put(self, name: str, key: str, fields: dict[str, Any], *, replace: bool = False) -> None:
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
                raise
            there = self._entries(name, (key,)).get(key)
            if there is None or not stored.same_content(there.fields, fields):
                raise InvalidContent("the operation ID was used for other content") from error
            return
        self._arrived(name, {key: value})

    def _after(self, last: Entry | None) -> int:
        """Now, or just after the entry this one follows when its clock was ahead."""

        now = self._clock_ms()
        return now if last is None else min(max(now, last.at + 1), stored.MAX_AT - 1)

    def _own_key(self, by: str, operation: str) -> str:
        return stored.entry_key(stored.OWN, endpoint_key(by), self._device, operation)

    def _scope(self, by: str, operation: str) -> str:
        return f"{endpoint_key(by)}\0{operation}"

    def _fingerprint(
        self, by: str, name: str, fields: Mapping[str, Any], operation: str
    ) -> tuple[str, str]:
        """The record of an operation: whose it is, and a digest of what it said."""

        content = f"{name}\0{stored.encode(fields)}".encode("utf-8", "surrogatepass")
        return self._scope(by, operation), hashlib.sha256(content).hexdigest()

    def _operation(
        self, by: str, name: str, fields: Mapping[str, Any], operation: str
    ) -> tuple[bool, str]:
        """Whether a ``done`` or ``mark`` is finished; other content under its ID is refused."""

        scope, content = self._fingerprint(by, name, fields, _nonempty(operation, "operation"))
        earlier = self._index.operation(scope)
        if self._index.locate(self._own_key(by, operation)) is not None or earlier not in (None, content):
            raise InvalidContent("the operation ID was used for other content")
        return earlier is not None, content

    def _remember(self, scope: str, content: str) -> None:
        try:
            self._index.remember(scope, content)
        except sqlite3.Error:
            pass

    def _compare(self, name: str) -> bool:
        """Record every entry of the file; looks at all keys once, at values only when new."""

        change = self._changes.get(name, 0)
        if self._compared.get(name) == change:
            return True
        keys = self._files.keys(name)
        missing = self._index.missing(name, keys)
        if missing:
            self._index.add(name, self._entries(name, missing).values())
        self._link(name, self._index.ends(name))
        if keys:
            self._compared[name] = change
        if missing:
            self._tell(name)
        return bool(keys)

    def _arrived(self, name: str, values: Mapping[str, str]) -> bool:
        """Record saved entries; when that fails the next comparison does it."""

        entries = [stored.decode(key, raw) for key, raw in values.items()]
        try:
            self._index.add(name, entries)
        except sqlite3.Error:
            self._stale(name)
            return False
        self._link(name, [(entry.by, entry.fields.get("to")) for entry in entries if entry.kind == stored.MESSAGE])
        return True

    def _stale(self, name: str) -> None:
        with self._lock:
            self._changes[name] = self._changes.get(name, 0) + 1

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
        for callback in tuple(self._watches.values()):
            try:
                callback(name)
            except Exception:
                continue


def _is_pair(name: str, first: str, second: str) -> bool:
    return default_conversation_id(endpoint_key(first), endpoint_key(second)) == name


def _is_address(value: str) -> bool:
    return parse_agent_uri(value) is not None or parse_user_uri(value) is not None


def _same_address(first: str, second: str) -> bool:
    """The same Agent on the same device, whatever owner spelling the address has."""

    mine, other = parse_agent_uri(first), parse_agent_uri(second)
    return mine is not None and other is not None and mine[1:] == other[1:]


def _nonempty(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidContent(f"{what} must not be empty")
    return value


def _limit(value: int) -> int:
    return max(1, min(int(value), PAGE_MAX))


def open_conversations(
    placement: Placement, database: Path, *, device: str, clock_ms: Callable[[], int] | None = None
) -> tuple[Conversations, Callable[[], None]]:
    """The conversations of this device and the function that closes them.

    For the daemon's composition only, which keeps the second value.  ``device``
    is this device's lasting ID, the same after a restart or a restored backup.
    """

    with storage_failures():
        index = ArrivalIndex(database)
    conversations = Conversations(
        placement, index, device, clock_ms or (lambda: time.time_ns() // 1_000_000)
    )

    def close() -> None:
        conversations._files.close()
        index.close()

    return conversations, close
