"""Contracts, data records, context and narrow block port seam for session plugins."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol


class SessionBlockPermissionError(PermissionError):
    """Raised when the bound agent lacks speech or author-edit permission."""


class SessionPluginTransientError(RuntimeError):
    """Raised on retryable generation or storage unavailability."""


class StalePluginRunError(RuntimeError):
    """Internal signal that a newer turn or shutdown superseded this plugin run."""


@dataclass(frozen=True, slots=True)
class VisibleMessage:
    block_id: str
    author: str
    body: str
    created_at_ms: int
    kind: str = "message"
    cursor: str | None = None
    private: bool = False
    plugin_name: str | None = None

    @property
    def effective_cursor(self) -> str:
        return self.cursor if self.cursor is not None else f"{int(self.created_at_ms):020d}:{self.block_id}"


@dataclass(frozen=True, slots=True)
class SessionBlock:
    block_id: str
    conversation_id: str
    kind: str
    author: str
    body: str
    tags: tuple[str, ...] = ()
    created_at_ms: int = 0
    edited_at_ms: int | None = None
    covered_cursor: str | None = None
    plugin_name: str | None = None


@dataclass(frozen=True, slots=True)
class TurnCompletion:
    agent_id: str
    conversation_id: str
    turn_id: str
    delivery_ids: tuple[str, ...]
    started_at_ms: int
    ended_at_ms: int
    source: str
    sender: str = ""
    legacy_conversation_id: str | None = None
    event_id: str | None = None


@dataclass(frozen=True, slots=True)
class SessionPluginConfig:
    enabled: bool = True
    min_turns: int = 1
    min_messages: int = 1
    min_interval_seconds: float = 0.0
    model: str | None = None
    max_input_messages: int = 40
    extra: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class RecapGenerationRequest:
    agent_id: str
    conversation_id: str
    previous_body: str | None
    previous_tags: tuple[str, ...]
    new_messages: tuple[VisibleMessage, ...]
    config: SessionPluginConfig


@dataclass(frozen=True, slots=True)
class RecapDraft:
    body: str
    tags: tuple[str, ...] = ()


ReadVisibleMessages = Callable[..., Sequence[VisibleMessage]]
ReadOwnBlock = Callable[..., SessionBlock | None]
WriteBlock = Callable[..., SessionBlock]
EditOwnBlock = Callable[..., SessionBlock]
ResolveConversationId = Callable[..., str | None]
RecapGenerator = Callable[[RecapGenerationRequest], RecapDraft]


@dataclass(frozen=True, slots=True)
class ConversationBlockPort:
    """Narrow callable seam for authenticated agent reads and post/own-edit writes."""

    read_visible_messages: ReadVisibleMessages
    read_own_block: ReadOwnBlock
    write_block: WriteBlock
    edit_own_block: EditOwnBlock
    resolve_conversation_id: ResolveConversationId | None = None
    is_private_conversation: Callable[[str], bool] | None = None


class SessionContext:
    """Host-built per-call execution context bound to one canonical agent and conversation."""

    def __init__(
        self, *, plugin_name: str, agent_id: str, conversation_id: str,
        config: SessionPluginConfig, port: ConversationBlockPort, cursor: str | None,
        idempotency_key: str, is_stale: Callable[[], bool],
        commit_write: Callable[[SessionBlock, str | None], bool],
    ) -> None:
        self._plugin_name = plugin_name
        self.agent_id = agent_id
        self.conversation_id = conversation_id
        self.config = config
        self._port = port
        self._host_cursor = cursor
        self._seeded_cursor: str | None = None
        self._latest_visible_cursor: str | None = None
        self._idempotency_key = idempotency_key
        self._is_stale = is_stale
        self._commit_write = commit_write

    def _effective_cursor(self) -> str | None:
        return self._host_cursor if self._host_cursor is not None else self._seeded_cursor

    def _ensure_fresh(self) -> None:
        if self._is_stale():
            raise StalePluginRunError("session plugin run superseded or host closing")

    def own_block(self, kind: str) -> SessionBlock | None:
        self._ensure_fresh()
        block = self._port.read_own_block(
            agent_id=self.agent_id, conversation_id=self.conversation_id, kind=kind,
        )
        if block is None or block.author != self.agent_id:
            return None
        if self._host_cursor is None and block.covered_cursor is not None:
            self._seeded_cursor = block.covered_cursor
        return block

    def new_visible_messages(self) -> tuple[VisibleMessage, ...]:
        self._ensure_fresh()
        after = self._effective_cursor()
        raw = self._port.read_visible_messages(
            agent_id=self.agent_id, conversation_id=self.conversation_id, after_cursor=after,
        )
        filtered = tuple(
            m for m in raw
            if not m.private and m.plugin_name is None and m.kind == "message"
            and m.body and m.body.strip() and (after is None or m.effective_cursor > after)
        )
        if filtered:
            self._latest_visible_cursor = filtered[-1].effective_cursor
        return filtered

    def write_block(
        self, *, kind: str, body: str, tags: Sequence[str] = (), covered_cursor: str | None = None,
    ) -> SessionBlock:
        self._ensure_fresh()
        cursor = covered_cursor if covered_cursor is not None else self._latest_visible_cursor
        written = self._port.write_block(
            agent_id=self.agent_id, conversation_id=self.conversation_id, kind=kind,
            body=body, tags=tuple(tags), idempotency_key=self._idempotency_key,
            covered_cursor=cursor, plugin_name=self._plugin_name,
        )
        if not self._commit_write(written, written.covered_cursor or cursor):
            raise StalePluginRunError("session plugin write completed after supersession")
        return written

    def edit_own_block(
        self, *, block_id: str, body: str, tags: Sequence[str] = (), covered_cursor: str | None = None,
    ) -> SessionBlock:
        self._ensure_fresh()
        cursor = covered_cursor if covered_cursor is not None else self._latest_visible_cursor
        edited = self._port.edit_own_block(
            agent_id=self.agent_id, conversation_id=self.conversation_id, block_id=block_id,
            body=body, tags=tuple(tags), idempotency_key=self._idempotency_key,
            covered_cursor=cursor, plugin_name=self._plugin_name,
        )
        if not self._commit_write(edited, edited.covered_cursor or cursor):
            raise StalePluginRunError("session plugin edit completed after supersession")
        return edited


class SessionPlugin(Protocol):
    """Post-turn session writer protocol."""

    name: str

    def on_turn_completed(self, turn: TurnCompletion, ctx: SessionContext) -> None: ...


__all__ = [
    "ConversationBlockPort", "EditOwnBlock", "ReadOwnBlock", "ReadVisibleMessages",
    "RecapDraft", "RecapGenerationRequest", "RecapGenerator", "ResolveConversationId",
    "SessionBlock", "SessionBlockPermissionError", "SessionContext", "SessionPlugin",
    "SessionPluginConfig", "SessionPluginTransientError", "StalePluginRunError",
    "TurnCompletion", "VisibleMessage", "WriteBlock",
]
