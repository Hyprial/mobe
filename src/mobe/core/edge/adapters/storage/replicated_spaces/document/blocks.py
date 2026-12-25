"""A file of independently mergeable records backed by one CRDT map."""

from __future__ import annotations

import json

from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from pycrdt import Doc, Map, MapEvent, Text

from mobe.core.edge.adapters.storage.replicated_spaces.api import (
    OrgFsError,
)

ROOT = "blocks"
ATOMIC_ROOT = "atomic_json"
ATOMIC_VALUE_KEY = "value"
ATOMIC_BLOCK_KEY = "__mobe_atomic_json__"


def entry_bytes(key: str, value: str) -> int:
    return len(key.encode("utf-8")) + len(value.encode("utf-8"))


def encode(values: dict[str, str]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def decode(content: str, *, max_entry_bytes: int | None = None) -> dict[str, str]:
    try:
        values = json.loads(content)
    except (ValueError, RecursionError) as error:
        raise OrgFsError("invalid-argument", {"message": "invalid block document"}) from error
    if not isinstance(values, dict) or not values or not all(
        type(key) is str and bool(key) and type(value) is str for key, value in values.items()
    ):
        raise OrgFsError("invalid-argument", {"message": "expected non-empty string blocks"})
    if max_entry_bytes is not None:
        for key, value in values.items():
            if entry_bytes(key, value) > max_entry_bytes:
                raise OrgFsError("too-large", {"maxBytes": max_entry_bytes, "use": "blob"})
    return values


def inspect_doc(doc: Doc) -> tuple[dict[str, str] | None, int]:
    try:
        raw = doc.get(ROOT, type=Map)
        keys = list(raw.keys())
    except (TypeError, ValueError):
        return None, 0
    if not keys:
        return None, 0
    values: dict[str, str] = {}
    max_bytes = 0
    for key in keys:
        try:
            value = raw[key]
        except (KeyError, TypeError, ValueError):
            return None, 0
        if type(key) is not str or not key or type(value) is not str:
            return None, 0
        size = entry_bytes(key, value)
        if size > max_bytes:
            max_bytes = size
        values[key] = value
    return values, max_bytes


EMPTY_BYTES = len("{}")


def _encoded_bytes(key: str, value: str) -> int:
    return len(encode({key: value}).encode()) - EMPTY_BYTES


def put(doc: Doc, key: str, value: str) -> int:
    """Set one key in one transaction; return how much ``encode`` of the map grew."""

    entries = doc.get(ROOT, type=Map)
    with doc.transaction():
        previous = entries.get(key)
        first = previous is None and len(entries) == 0
        entries[key] = value
    if previous is not None:
        return _encoded_bytes(key, value) - _encoded_bytes(key, previous)
    return _encoded_bytes(key, value) + (0 if first else len(","))


def keys(doc: Doc) -> tuple[str, ...]:
    """Every key, without reading a value."""

    return tuple(doc.get(ROOT, type=Map).keys())


def read(doc: Doc, wanted: Iterable[str]) -> dict[str, str]:
    """The values of the wanted keys that exist."""

    entries = doc.get(ROOT, type=Map)
    with doc.transaction():
        found = {key: entries.get(key) for key in wanted}
    return {key: value for key, value in found.items() if type(value) is str}


@contextmanager
def changed_keys(doc: Doc) -> Iterator[list[str] | None]:
    """Collect the keys the body changes, from the map's own change event.

    The answer is ``None`` when the document has no block map yet: there is
    nothing to observe, and the caller must compare the whole key set.
    """

    if ROOT not in doc.keys():
        yield None
        return
    changed: list[str] = []

    def collect(event: MapEvent) -> None:
        changed.extend(event.keys)

    entries = doc.get(ROOT, type=Map)
    subscription = entries.observe(collect)
    try:
        yield changed
    finally:
        entries.unobserve(subscription)


def validate_atomic_json(content: str) -> None:
    try:
        parsed = json.loads(content)
    except (ValueError, RecursionError) as error:
        raise OrgFsError("invalid-argument", {"message": "invalid atomic JSON"}) from error
    if not isinstance(parsed, dict):
        raise OrgFsError("invalid-argument", {"message": "atomic JSON must be an object"})


def inspect_atomic_json(doc: Doc) -> tuple[bool, str | None]:
    """Distinguish an absent atomic value from a malformed document."""
    if ATOMIC_ROOT not in doc.keys():
        return False, None
    try:
        atomic = doc.get(ATOMIC_ROOT, type=Map)
        if not len(atomic):
            return False, None
        value = atomic.get(ATOMIC_VALUE_KEY)
        if len(atomic) != 1 or type(value) is not str:
            return True, None
        validate_atomic_json(value)
    except (TypeError, ValueError, OrgFsError):
        return True, None
    return True, value


def is_atomic_json(doc: Doc) -> bool:
    try:
        atomic = doc.get(ATOMIC_ROOT, type=Map)
        return type(atomic.get(ATOMIC_VALUE_KEY)) is str
    except (TypeError, ValueError):
        return False


def materialize(doc: Doc) -> str:
    if is_atomic_json(doc):
        return str(doc.get(ATOMIC_ROOT, type=Map)[ATOMIC_VALUE_KEY])
    values = doc.get(ROOT, type=Map).to_py()
    return encode(values)


def replace_atomic_json(doc: Doc, content: str) -> None:
    blocks = doc.get(ROOT, type=Map)
    atomic = doc.get(ATOMIC_ROOT, type=Map)
    text = doc.get("text", type=Text)
    with doc.transaction():
        if len(text):
            del text[:]
        for key in list(blocks.keys()):
            del blocks[key]
        blocks[ATOMIC_BLOCK_KEY] = ""
        for key in list(atomic.keys()):
            del atomic[key]
        atomic[ATOMIC_VALUE_KEY] = content


def replace_blocks(doc: Doc, content: str) -> None:
    values = decode(content)
    blocks = doc.get(ROOT, type=Map)
    atomic = doc.get(ATOMIC_ROOT, type=Map)
    with doc.transaction():
        for key in list(atomic.keys()):
            del atomic[key]
        for key in set(blocks.keys()) - values.keys():
            del blocks[key]
        for key, value in values.items():
            if blocks.get(key) != value:
                blocks[key] = value
