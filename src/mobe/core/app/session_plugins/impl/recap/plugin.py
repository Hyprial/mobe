"""Recap session plugin: maintains one incremental recap block per (agent, conversation)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from .prompt import parse_recap_response
from ..contracts import (
    RecapGenerationRequest,
    RecapGenerator,
    SessionContext,
    SessionPluginTransientError,
    TurnCompletion,
)

RECAP_BLOCK_KIND = "recap"
_CADENCE_STATE_CAPACITY = 4_096


@dataclass(slots=True)
class _CadenceState:
    turns_pending: int = 0
    last_counted_turn_id: str | None = None
    last_written_monotonic: float | None = None


class RecapPlugin:
    """First session plugin: incremental conversation recap writer."""

    name = "recap"

    def __init__(
        self, *, generator: RecapGenerator, monotonic: Callable[[], float] = time.monotonic,
        state_capacity: int = _CADENCE_STATE_CAPACITY,
    ) -> None:
        if state_capacity < 1:
            raise ValueError("state_capacity must be positive")
        self._generator = generator
        self._monotonic = monotonic
        self._capacity = state_capacity
        self._lock = threading.Lock()
        self._states: OrderedDict[tuple[str, str], _CadenceState] = OrderedDict()

    def on_turn_completed(self, turn: TurnCompletion, ctx: SessionContext) -> None:
        if not ctx.config.enabled:
            return
        existing = ctx.own_block(RECAP_BLOCK_KIND)
        if existing is not None and existing.published:
            return
        messages = ctx.new_visible_messages()
        if not messages:
            return
        key = (ctx.agent_id, ctx.conversation_id)
        if not self._should_generate(key, turn.turn_id, len(messages), ctx, self._monotonic()):
            return
        batch = sorted(messages, key=lambda m: m.effective_cursor)[:ctx.config.max_input_messages]
        request = RecapGenerationRequest(
            agent_id=ctx.agent_id,
            conversation_id=ctx.conversation_id,
            previous_body=existing.body if existing is not None else None,
            previous_tags=existing.tags if existing is not None else (),
            new_messages=tuple(batch),
            config=ctx.config, member=turn.member,
        )
        draft = self._generator(request)
        if draft is None:
            return
        normalized = parse_recap_response(
            draft.body, fallback_tags=draft.tags or (existing.tags if existing is not None else ()),
        )
        if not normalized.body:
            raise SessionPluginTransientError("recap generator returned empty body")
        tags = draft.tags or normalized.tags
        cursor = batch[-1].effective_cursor
        if existing is None:
            ctx.write_block(kind=RECAP_BLOCK_KIND, body=normalized.body, tags=tags, covered_cursor=cursor)
        else:
            ctx.edit_own_block(block_id=existing.block_id, body=normalized.body, tags=tags, covered_cursor=cursor)
        with self._lock:
            state = self._state(key)
            state.turns_pending = 0
            state.last_written_monotonic = self._monotonic()

    def _state(self, key: tuple[str, str]) -> _CadenceState:
        state = self._states.get(key)
        if state is not None:
            self._states.move_to_end(key)
            return state
        while len(self._states) >= self._capacity:
            self._states.popitem(last=False)
        state = _CadenceState()
        self._states[key] = state
        return state

    def _should_generate(
        self, key: tuple[str, str], turn_id: str, msg_count: int, ctx: SessionContext, now: float,
    ) -> bool:
        with self._lock:
            state = self._state(key)
            if state.last_counted_turn_id != turn_id:
                state.turns_pending += 1
                state.last_counted_turn_id = turn_id
            if state.turns_pending < ctx.config.min_turns or msg_count < ctx.config.min_messages:
                return False
            if (
                state.last_written_monotonic is not None
                and ctx.config.min_interval_seconds > 0.0
                and now - state.last_written_monotonic < ctx.config.min_interval_seconds
            ):
                return False
            return True


__all__ = ["RECAP_BLOCK_KIND", "RecapPlugin"]
