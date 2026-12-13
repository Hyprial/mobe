"""Posting and projection of typed conversation blocks."""

from __future__ import annotations

import json
import re
from typing import Any

from mobe.core.domain.messaging.conversations.ids import endpoint_key


def tags_for(kind: str, tags: object) -> tuple[str, ...]:
    if kind != "recap" or not isinstance(tags, list) or len(tags) > 8:
        raise ValueError("tags require a recap and at most eight entries")
    if any(not isinstance(tag, str) or not re.fullmatch(r"[^#\s]{1,32}", tag) for tag in tags):
        raise ValueError("invalid recap tag")
    return tuple(dict.fromkeys(tags))


def posted_block(params: dict[str, Any]) -> dict[str, Any]:
    kind = params.get("kind", "message")
    if kind == "message" and "tags" not in params:
        return {}
    if kind != "recap":
        raise ValueError("expected message or recap, tags are only valid for recaps")
    message = params.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError("a recap needs 1-4000 characters")
    return {"kind": "recap", "tags": list(tags_for(kind, params.get("tags", [])))}


def direct_metadata(payload: bytes) -> dict[str, Any]:
    try:
        data = json.loads(payload)
        if isinstance(data, dict) and data.get("kind") == "recap":
            return posted_block(data)
    except ValueError:
        return {}
    return {}


def recap_fields(block_id: str, sender: str, tags: tuple[str, ...] | list[str]) -> dict[str, Any]:
    return {
        "kind": "recap", "blockId": block_id, "author": endpoint_key(sender),
        "tags": list(tags), "published": False,
    }
