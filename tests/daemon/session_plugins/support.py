"""In-memory ConversationBlockPort test double for session plugin tests."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import NAMESPACE_URL, uuid5

from mobe.core.app.session_plugins import (
    ConversationBlockPort,
    SessionBlock,
    SessionBlockPermissionError,
    TurnCompletion,
    require_active_turn,
    VisibleMessage,
)


def stable_agent_block_id(conversation_id: str, agent_id: str, kind: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"mobe:block:{conversation_id}:{agent_id}:{kind}"))


@dataclass(slots=True)
class RecordedCall:
    op: str
    agent_id: str
    conversation_id: str
    block_id: str
    body: str
    tags: tuple[str, ...]
    idempotency_key: str
    covered_cursor: str | None
    plugin_name: str | None


class InMemoryBlockStore:
    """Thread-safe test double enforcing membership, author-only edits and idempotency."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: dict[str, list[VisibleMessage]] = {}
        self._blocks: dict[tuple[str, str], SessionBlock] = {}
        self._idempotency: dict[tuple[str, str], SessionBlock] = {}
        self._members: dict[str, set[str]] = {}
        self._private: set[str] = set()
        self.calls: list[RecordedCall] = []
        self._clock = 1_000

    def allow_member(self, conversation_id: str, agent_id: str) -> None:
        with self._lock:
            self._members.setdefault(conversation_id, set()).add(agent_id)

    def revoke_member(self, conversation_id: str, agent_id: str) -> None:
        with self._lock:
            self._members.setdefault(conversation_id, set()).discard(agent_id)

    def mark_private(self, conversation_id: str) -> None:
        with self._lock:
            self._private.add(conversation_id)

    def append_message(
        self, conversation_id: str, *, block_id: str, author: str, body: str,
        created_at_ms: int, kind: str = "message", private: bool = False, plugin_name: str | None = None,
    ) -> VisibleMessage:
        msg = VisibleMessage(block_id, author, body, created_at_ms, kind=kind, private=private, plugin_name=plugin_name)
        with self._lock:
            self._messages.setdefault(conversation_id, []).append(msg)
        return msg

    def block_for(self, conversation_id: str, agent_id: str, kind: str = "recap") -> SessionBlock | None:
        bid = stable_agent_block_id(conversation_id, agent_id, kind)
        with self._lock:
            return self._blocks.get((conversation_id, bid))

    def as_port(self, *, resolve_conversation_id=None) -> ConversationBlockPort:
        return ConversationBlockPort(
            read_visible_messages=self.read_visible_messages,
            read_own_block=self.read_own_block,
            write_block=self.write_block,
            edit_own_block=self.edit_own_block,
            resolve_conversation_id=resolve_conversation_id,
            is_private_conversation=self.is_private_conversation,
        )

    def is_private_conversation(self, conversation_id: str) -> bool:
        with self._lock:
            return conversation_id in self._private

    def _require_member(self, conversation_id: str, agent_id: str) -> None:
        members = self._members.get(conversation_id)
        if members is not None and agent_id not in members:
            raise SessionBlockPermissionError(f"{agent_id} is not a member of {conversation_id}")

    def read_visible_messages(
        self, *, binding: TurnCompletion, after_cursor: str | None = None,
    ) -> Sequence[VisibleMessage]:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        with self._lock:
            self._require_member(conversation_id, agent_id)
            items = list(self._messages.get(conversation_id, ()))
        return tuple(items) if after_cursor is None else tuple(m for m in items if m.effective_cursor > after_cursor)

    def read_own_block(self, *, binding: TurnCompletion, kind: str) -> SessionBlock | None:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        bid = stable_agent_block_id(conversation_id, agent_id, kind)
        with self._lock:
            self._require_member(conversation_id, agent_id)
            block = self._blocks.get((conversation_id, bid))
            return block if block is not None and block.author == agent_id else None

    def write_block(
        self, *, binding: TurnCompletion, kind: str, body: str,
        tags: tuple[str, ...] = (), idempotency_key: str,
        covered_cursor: str | None = None, plugin_name: str | None = None,
    ) -> SessionBlock:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        with self._lock:
            self._require_member(conversation_id, agent_id)
            if (agent_id, idempotency_key) in self._idempotency:
                return self._idempotency[(agent_id, idempotency_key)]
            self._clock += 1
            bid = stable_agent_block_id(conversation_id, agent_id, kind)
            block = SessionBlock(
                bid, conversation_id, kind, agent_id, body, tuple(tags),
                self._clock, None, covered_cursor, plugin_name,
            )
            self._blocks[(conversation_id, bid)] = block
            self._idempotency[(agent_id, idempotency_key)] = block
            self._messages.setdefault(conversation_id, []).append(
                VisibleMessage(bid, agent_id, body, self._clock, private=False, kind=kind, plugin_name=plugin_name)
            )
            self.calls.append(RecordedCall("write", agent_id, conversation_id, bid, body, tuple(tags), idempotency_key, covered_cursor, plugin_name))
            return block

    def edit_own_block(
        self, *, binding: TurnCompletion, block_id: str, body: str,
        tags: tuple[str, ...] = (), idempotency_key: str,
        covered_cursor: str | None = None, plugin_name: str | None = None,
    ) -> SessionBlock:
        require_active_turn(binding)
        agent_id, conversation_id = binding.agent_id, binding.conversation_id
        with self._lock:
            self._require_member(conversation_id, agent_id)
            if (agent_id, idempotency_key) in self._idempotency:
                return self._idempotency[(agent_id, idempotency_key)]
            stored = self._blocks.get((conversation_id, block_id))
            if stored is None or stored.author != agent_id:
                raise SessionBlockPermissionError("only the author may edit this block")
            self._clock += 1
            updated = replace(stored, body=body, tags=tuple(tags), edited_at_ms=self._clock, covered_cursor=covered_cursor, plugin_name=plugin_name)
            self._blocks[(conversation_id, block_id)] = updated
            self._idempotency[(agent_id, idempotency_key)] = updated
            self.calls.append(RecordedCall("edit", agent_id, conversation_id, block_id, body, tuple(tags), idempotency_key, covered_cursor, plugin_name))
            return updated
