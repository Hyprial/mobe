"""A file of independently mergeable records backed by one CRDT map."""

from __future__ import annotations

import json

from pycrdt import Doc, Map

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

ROOT = "blocks"


def encode(values: dict[str, str]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def decode(content: str) -> dict[str, str]:
    try:
        values = json.loads(content)
    except ValueError as error:
        raise OrgFsError("invalid-argument", {"message": "invalid block document"}) from error
    if not isinstance(values, dict) or not values or not all(
        key and isinstance(value, str) for key, value in values.items()
    ):
        raise OrgFsError("invalid-argument", {"message": "expected non-empty string blocks"})
    return values


def materialize(doc: Doc) -> str:
    return encode(doc.get(ROOT, type=Map).to_py())


def replace_blocks(doc: Doc, content: str) -> None:
    values = decode(content)
    blocks = doc.get(ROOT, type=Map)
    with doc.transaction():
        for key in set(blocks.keys()) - values.keys():
            del blocks[key]
        for key, value in values.items():
            if blocks.get(key) != value:
                blocks[key] = value
