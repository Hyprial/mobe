"""In-memory feed reference index, ref parser, and opaque cursor codec (slice 4c).

Decision notes (feed/recap slice 4c, #746 §4, 2026-12-13):

- The daemon keeps only an in-memory per-conversation index of published recap
  blocks, reply chains, and sort keys — never a separate feed store.  Local
  commits or remote merges refresh or invalidate affected conversations;
  restarts rebuild directly from readable conversations.
- Every query and interaction re-verifies current conversation ACL and block
  publish state against the live conversation projections, evicting revoked
  conversations immediately.
- ``mobe://feed/<conversationId>/<blockId>`` is the single feed ref grammar.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
from dataclasses import dataclass
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

_REF_RE = re.compile(r"^mobe://feed/([cg]\.[a-z2-7]{26})/([^\s/]+)\Z")
_CURSOR_MAX_CHARS = 4096


def format_feed_ref(conversation_id: str, block_id: str) -> str:
    return f"mobe://feed/{conversation_id}/{block_id}"


def parse_feed_ref(ref: str) -> tuple[str, str]:
    match = _REF_RE.match(ref)
    if match is None:
        raise DaemonRequestError(
            ipc_errors.FEED_REF_INVALID,
            "the reference is not a mobe feed reference",
            {"ref": ref},
        )
    return match.group(1), match.group(2)


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str, *, scope: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(token, str) or not token or len(token) > _CURSOR_MAX_CHARS:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "invalid feed cursor")
    padded = token + "=" * (-len(token) % 4)
    try:
        parsed = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "invalid feed cursor") from None
    if not isinstance(parsed, dict):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "invalid feed cursor")
    for key, value in scope.items():
        if parsed.get(key) != value:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "cursor does not match this caller and filter",
            )
    return parsed


@dataclass(frozen=True, slots=True)
class IndexedBlockRef:
    """Lightweight identity and sort key for one published recap block (no content/names)."""

    conversation_id: str
    block_id: str
    published_at_ms: int
    created_at_ms: int


@dataclass(frozen=True, slots=True)
class IndexedConversation:
    """Lightweight per-conversation index entry: identity, org scope, version fingerprint, sort keys."""

    conversation_id: str
    org: str | None
    version_fingerprint: str
    blocks: tuple[IndexedBlockRef, ...]


class FeedIndex:
    """Pure in-memory index keyed by conversationId with explicit invalidation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_conversation: dict[str, IndexedConversation] = {}

    def get(self, conversation_id: str) -> IndexedConversation | None:
        with self._lock:
            return self._by_conversation.get(conversation_id)

    def put(self, indexed: IndexedConversation) -> IndexedConversation:
        with self._lock:
            self._by_conversation[indexed.conversation_id] = indexed
            return indexed

    def invalidate(self, conversation_id: str) -> None:
        with self._lock:
            self._by_conversation.pop(conversation_id, None)

    def retain_only(self, conversation_ids: set[str]) -> None:
        with self._lock:
            for cid in list(self._by_conversation):
                if cid not in conversation_ids:
                    del self._by_conversation[cid]

    def clear(self) -> None:
        with self._lock:
            self._by_conversation.clear()

    def conversation_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._by_conversation))


__all__ = [
    "FeedIndex",
    "IndexedBlockRef",
    "IndexedConversation",
    "decode_cursor",
    "encode_cursor",
    "format_feed_ref",
    "parse_feed_ref",
]
