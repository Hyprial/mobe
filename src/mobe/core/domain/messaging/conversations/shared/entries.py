# The stored form of a conversation file (design conversation-files-2026-12-24):
# - One key per entry.  A message, an edit and a recall are never overwritten
#   and no key is ever deleted.  A mark has one key per person, message and
#   label and is the only entry whose value its writer replaces.
# - A key is derived from author, writing device and operation ID, so a repeated
#   call finds its own entry again instead of adding a second one.
# - A message carries ``writer``, a token of the device that wrote it and this
#   file, and ``n``, its number among that writer's messages here: 1, 2, 3 and
#   so on, whoever the author is.  A repeated operation keeps its first number.
#   They let a reader store "handled up to n of each writer".  Accepted cost: a
#   device restored from an old backup may give a number a second time.
# - A mark carries the last ``MARK_OPERATIONS`` operations that set it, as
#   digests, so that repeating an old one is recognised without the local index
#   (``index``) and does not undo a newer one.  Not recognised once the index is
#   lost as well: an operation with that many newer ones on the same mark, or
#   one whose value lost against another device of the same person.  Such a
#   repeat sets the mark again.
# - ``at`` is the sender's clock in milliseconds.  It orders the history, never
#   what is new on this device (``index``).
# - An entry this version cannot read is ``Unknown``: it is shown as such and
#   stays in the file as it is.
"""Entries of a conversation file: kinds, keys, encoding and decoding."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any

from mobe.core.domain.messaging.conversations.ids import endpoint_key

MESSAGE = "message"
EDIT = "edit"
RECALL = "recall"
MARK = "mark"
OVERLAYS = (EDIT, RECALL, MARK)
MAX_AT = 2**53
MARK_OPERATIONS = 20
OWN = "entry"


@dataclass(frozen=True, slots=True)
class Message:
    """One message as it reads now: last edit, recall and marks applied.

    ``text`` is empty once the message is recalled.  ``marks`` holds
    ``(label, person)`` pairs.  ``to`` is the other end of a private
    conversation and None in a group.
    """

    id: str
    conversation: str
    sender: str
    at: int
    text: str
    reply_to: str | None = None
    mentions: tuple[str, ...] = ()
    edited_at: int | None = None
    recalled: bool = False
    marks: tuple[tuple[str, str], ...] = ()
    to: str | None = None


@dataclass(frozen=True, slots=True)
class Edit:
    """One saved change of a message's text."""

    text: str
    at: int


@dataclass(frozen=True, slots=True)
class Unknown:
    """An entry of a newer version: its kind and fields as written."""

    id: str
    conversation: str
    at: int
    kind: str | None
    fields: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Entry:
    """One stored entry, decoded; ``target`` is the message it belongs to."""

    key: str
    kind: str
    at: int
    by: str
    target: str | None
    fields: Mapping[str, Any]


def entry_key(kind: str, *parts: str) -> str:
    """The key of an entry, derived from what makes it one entry."""

    digest = hashlib.sha256(json.dumps([kind, *parts]).encode()).digest()[:20]
    return f"{kind}." + base64.b32encode(digest).decode("ascii").lower()


def token(*parts: str) -> str:
    """A short stable name for the parts that does not show them."""

    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def encode(fields: Mapping[str, Any]) -> str:
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def same_content(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """Whether two entries say the same, whenever each was written and numbered."""

    return {**first, "at": 0, "n": 0} == {**second, "at": 0, "n": 0}


def _number(value: object) -> bool:
    return type(value) is int and 0 < value < MAX_AT


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


_FIELDS = {
    MESSAGE: lambda f: _text(f.get("text")) and _text(f.get("writer")) and _number(f.get("n"))
    and all(f.get(name) is None or _text(f[name]) for name in ("replyTo", "to"))
    and isinstance(f.get("mentions", []), list)
    and all(_text(item) for item in f.get("mentions", [])),
    EDIT: lambda f: _text(f.get("target")) and _text(f.get("text")),
    RECALL: lambda f: _text(f.get("target")) and type(f.get("recalled")) is bool,
    MARK: lambda f: _text(f.get("target")) and _text(f.get("label")) and type(f.get("on")) is bool
    and isinstance(f.get("operations"), list) and all(_text(item) for item in f["operations"]),
}


def decode(key: str, raw: str) -> Entry:
    """Decode one value; anything unexpected becomes an entry of unknown kind."""

    try:
        fields = json.loads(raw)
        encode(fields).encode()
    except (ValueError, RecursionError):
        fields = {}
    if not isinstance(fields, dict):
        fields = {}
    at = fields.get("at")
    at = at if type(at) is int and 0 <= at < MAX_AT else None
    kind = fields.get("kind")
    check = _FIELDS.get(kind) if isinstance(kind, str) else None
    if check is None or at is None or not _text(fields.get("by")) or not check(fields):
        return Entry(key, "", at or 0, "", None, fields)
    target = fields.get("replyTo") if kind == MESSAGE else fields["target"]
    return Entry(key, kind, at, fields["by"], target, fields)


def same_person(first: str, second: str) -> bool:
    return endpoint_key(first) == endpoint_key(second)


def unknown(entry: Entry, conversation: str) -> Unknown:
    kind = entry.fields.get("kind")
    return Unknown(entry.key, conversation, entry.at, kind if isinstance(kind, str) else None, entry.fields)


def by_author(message: Entry, overlays: list[Entry], kind: str) -> list[Entry]:
    """The entries of one kind that the message's own author wrote, oldest first."""

    mine = [item for item in overlays if item.kind == kind and same_person(item.by, message.by)]
    return sorted(mine, key=lambda item: (item.at, item.key))


def fold(message: Entry, conversation: str, overlays: list[Entry]) -> Message:
    """Apply the entries that belong to a message; only its author edits or recalls."""

    edits = by_author(message, overlays, EDIT)
    recalls = by_author(message, overlays, RECALL)
    recalled = bool(recalls) and recalls[-1].fields["recalled"]
    text = edits[-1].fields["text"] if edits else message.fields["text"]
    return Message(
        id=message.key, conversation=conversation, sender=message.by, at=message.at,
        text="" if recalled else text,
        reply_to=message.target, mentions=tuple(message.fields.get("mentions", ())),
        edited_at=edits[-1].at if edits else None, recalled=recalled,
        marks=tuple(sorted(
            (item.fields["label"], item.by) for item in overlays if item.kind == MARK and item.fields["on"]
        )),
        to=message.fields.get("to"),
    )
