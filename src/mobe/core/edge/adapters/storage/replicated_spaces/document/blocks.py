"""A file of independently mergeable records backed by one CRDT map."""

from __future__ import annotations

import json

from pycrdt import Doc, Map

from mobe.core.edge.adapters.storage.replicated_spaces.api import (
    OrgFsError,
)

ROOT = "blocks"
ATOMIC_JSON_KEY = "__mobe_atomic_json__"


def entry_bytes(key: str, value: str) -> int:
    return len(key.encode("utf-8")) + len(value.encode("utf-8"))


def encode(values: dict[str, str]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def decode(content: str, *, max_entry_bytes: int | None = None) -> dict[str, str]:
    try:
        values = json.loads(content)
    except ValueError as error:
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


def materialize(doc: Doc) -> str:
    values = doc.get(ROOT, type=Map).to_py()
    if set(values) == {ATOMIC_JSON_KEY}:
        return values[ATOMIC_JSON_KEY]
    return encode(values)


def replace_blocks(doc: Doc, content: str) -> None:
    values = decode(content)
    blocks = doc.get(ROOT, type=Map)
    with doc.transaction():
        for key in set(blocks.keys()) - values.keys():
            del blocks[key]
        for key, value in values.items():
            if blocks.get(key) != value:
                blocks[key] = value
