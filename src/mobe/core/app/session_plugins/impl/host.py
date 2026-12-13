"""SessionPluginHost: single HookBus subscriber running post-turn plugins outside actor turns."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from mobe.kernel import DaemonRequestError, HookEvent, ipc_errors

from .binding import resolve_turn_bindings
from .contracts import (
    ConversationBlockPort,
    SessionBlockPermissionError,
    SessionContext,
    SessionPlugin,
    SessionPluginConfig,
    SessionPluginTransientError,
    StalePluginRunError,
    TurnCompletion,
)

SESSION_PLUGIN_EVENTS: tuple[str, ...] = ("turn.completed",)
_ACTIVE_TURN: ContextVar[TurnCompletion | None] = ContextVar("session_plugin_turn", default=None)


def require_active_turn(binding: TurnCompletion) -> None:
    """Accept only the exact completion the host is dispatching in this context."""

    if not isinstance(binding, TurnCompletion) or _ACTIVE_TURN.get() is not binding:
        raise SessionBlockPermissionError("operation requires the current session turn")


_PERMANENT_CODES = frozenset(
    {ipc_errors.CONVERSATION_NOT_MEMBER, ipc_errors.CONVERSATION_NOT_FOUND,
     ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.INVALID_ARGUMENT, ipc_errors.TARGET_NOT_FOUND}
)


def _is_permanent(error: BaseException) -> bool:
    if isinstance(error, (SessionBlockPermissionError, PermissionError, ValueError, TypeError, KeyError)):
        return True
    return isinstance(error, DaemonRequestError) and str(getattr(error, "code", "")) in _PERMANENT_CODES


def _is_retryable(error: BaseException) -> bool:
    return not _is_permanent(error) and isinstance(
        error, (SessionPluginTransientError, TimeoutError, OSError, DaemonRequestError, RuntimeError),
    )


@dataclass(slots=True)
class _ScopeState:
    generation: int = 0
    running: bool = False
    active_turn_id: str | None = None
    pending: TurnCompletion | None = None
    wake: threading.Event = field(default_factory=threading.Event)


class SessionPluginHost:
    """Single bus consumer scheduling static post-turn session plugins off actor turns."""

    def __init__(
        self, *, plugins: Sequence[SessionPlugin], conversation_port: ConversationBlockPort | None = None,
        config_reader: Callable[[str], SessionPluginConfig] | None = None,
        binding_resolver: Callable[[HookEvent], Sequence[TurnCompletion]] | None = None,
        inbox: Any = None, logger: Callable[..., None] | None = None,
        max_workers: int = 4, max_retries: int = 2, retry_backoff_seconds: float = 0.25,
        completed_cache_size: int = 4_096, monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_workers < 1 or max_retries < 0 or retry_backoff_seconds < 0 or completed_cache_size < 1:
            raise ValueError("invalid session plugin host configuration")
        self._plugins = tuple(plugins)
        names = [getattr(p, "name", "") for p in self._plugins]
        if any(not isinstance(n, str) or not n.strip() for n in names) or len(set(names)) != len(names):
            raise ValueError("session plugins must declare unique non-empty names")
        self._port = conversation_port
        self._config_reader = config_reader or (lambda _n: SessionPluginConfig())
        self._binding_resolver = binding_resolver
        self._inbox = inbox
        self._logger = logger
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff_seconds
        self._cache_size = completed_cache_size
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._closing = False
        self._closed = False
        self._scopes: dict[tuple[str, str, str], _ScopeState] = {}
        self._completed: OrderedDict[tuple[str, str, str, str], None] = OrderedDict()
        self._futures: set[Future[None]] = set()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="session-plugin")

    @property
    def plugin_names(self) -> tuple[str, ...]:
        return tuple(p.name for p in self._plugins)

    def bind_conversation_port(self, port: ConversationBlockPort) -> None:
        with self._lock:
            self._port = port

    def observe(self, event: HookEvent) -> None:
        if event.event != "turn.completed":
            return
        with self._lock:
            if self._closing or not self._plugins or self._port is None:
                return
            port = self._port
        for turn in self._resolve(event, port):
            for plugin in self._plugins:
                self._schedule(plugin, turn)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = self._monotonic() + max(0.0, timeout)
        with self._idle:
            while any(s.running or s.pending is not None for s in self._scopes.values()):
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
            return True

    def close(self, timeout: float = 5.0) -> bool:
        if timeout < 0:
            raise ValueError("session plugin host close timeout must not be negative")
        deadline = self._monotonic() + timeout
        with self._idle:
            self._closing = True
            for scope in self._scopes.values():
                scope.pending = None
                scope.wake.set()
            futures = tuple(self._futures)
        drained = True
        for future in futures:
            try:
                future.result(timeout=max(0.0, deadline - self._monotonic()))
            except TimeoutError:
                drained = False
            except Exception:
                pass
        with self._idle:
            if any(s.running for s in self._scopes.values()):
                drained = False
            shutdown = not self._closed
            self._closed = True
        if shutdown:
            self._executor.shutdown(wait=False, cancel_futures=True)
        return drained

    def _resolve(self, event: HookEvent, port: ConversationBlockPort) -> tuple[TurnCompletion, ...]:
        try:
            if self._binding_resolver is not None:
                return tuple(self._binding_resolver(event))
            return resolve_turn_bindings(
                event, inbox=self._inbox,
                resolve_conversation_id=port.resolve_conversation_id,
                is_private_conversation=port.is_private_conversation,
            )
        except Exception as error:
            self._log("warn", "session_plugins.binding_failed", actor=event.actor, errorType=type(error).__name__)
            return ()

    def _schedule(self, plugin: SessionPlugin, turn: TurnCompletion) -> None:
        turn_key = (plugin.name, turn.agent_id, turn.conversation_id, turn.turn_id)
        scope_key = (plugin.name, turn.agent_id, turn.conversation_id)
        with self._lock:
            if self._closing:
                return
            if turn_key in self._completed:
                self._completed.move_to_end(turn_key)
                return
            scope = self._scopes.setdefault(scope_key, _ScopeState())
            if scope.running and scope.active_turn_id == turn.turn_id:
                return
            if scope.pending is not None and scope.pending.turn_id == turn.turn_id:
                merged = tuple(dict.fromkeys((*scope.pending.delivery_ids, *turn.delivery_ids)))
                scope.pending = replace(turn, delivery_ids=merged)
                return
            scope.generation += 1
            scope.pending = turn
            scope.wake.set()
            if scope.running:
                return
            scope.running = True
            try:
                future = self._executor.submit(self._run_scope, plugin, scope_key)
            except RuntimeError:
                scope.running = False
                scope.pending = None
                self._idle.notify_all()
                return
            self._futures.add(future)
        future.add_done_callback(lambda f: self._discard_future(f, scope))

    def _discard_future(self, future: Future[None], scope: _ScopeState) -> None:
        with self._idle:
            self._futures.discard(future)
            if future.cancelled():
                scope.running = False
                self._idle.notify_all()

    def _run_scope(self, plugin: SessionPlugin, scope_key: tuple[str, str, str]) -> None:
        while True:
            with self._lock:
                scope = self._scopes[scope_key]
                if self._closing or scope.pending is None:
                    scope.running, scope.active_turn_id = False, None
                    self._idle.notify_all()
                    return
                turn, scope.pending = scope.pending, None
                run_gen, scope.active_turn_id, port = scope.generation, turn.turn_id, self._port
                scope.wake.clear()
            if port is None:
                continue
            if self._execute_turn(plugin, turn, scope, run_gen, port) == "done":
                self._record_completed((plugin.name, turn.agent_id, turn.conversation_id, turn.turn_id))

    def _execute_turn(
        self, plugin: SessionPlugin, turn: TurnCompletion, scope: _ScopeState,
        run_gen: int, port: ConversationBlockPort,
    ) -> str:
        idem_key = f"session-plugin:{plugin.name}:{turn.agent_id}:{turn.conversation_id}:{turn.turn_id}"
        for attempt in range(self._max_retries + 1):
            if self._is_stale(scope, run_gen):
                self._log("info", "session_plugins.stale_dropped", plugin=plugin.name, turnId=turn.turn_id)
                return "stale"
            try:
                token = _ACTIVE_TURN.set(turn)
                try:
                    config = self._read_config(plugin.name)
                    if not config.enabled or port.is_private_conversation(turn.conversation_id) is not False:
                        return "done"
                    previous = port.read_own_block(binding=turn, kind=plugin.name)
                    if previous and (
                        previous.author != turn.agent_id or previous.conversation_id != turn.conversation_id
                        or previous.kind != plugin.name or previous.plugin_name != plugin.name
                    ):
                        raise SessionBlockPermissionError("block does not belong to this plugin turn")
                    ctx = SessionContext(
                        plugin_name=plugin.name, binding=turn, config=config, port=port,
                        initial=previous, idempotency_key=idem_key,
                        is_stale=lambda: self._is_stale(scope, run_gen),
                    )
                    plugin.on_turn_completed(turn, ctx)
                finally:
                    _ACTIVE_TURN.reset(token)
                return "done"
            except StalePluginRunError:
                self._log("info", "session_plugins.stale_dropped", plugin=plugin.name, turnId=turn.turn_id)
                return "stale"
            except Exception as error:
                retryable = _is_retryable(error)
                if retryable and attempt < self._max_retries:
                    delay = self._retry_backoff * (attempt + 1)
                    if delay > 0:
                        scope.wake.wait(delay)
                    if self._is_stale(scope, run_gen):
                        self._log("info", "session_plugins.stale_dropped", plugin=plugin.name, turnId=turn.turn_id)
                        return "stale"
                    continue
                self._log(
                    "warn", "session_plugins.plugin_failed", plugin=plugin.name, agent=turn.agent_id,
                    conversation=turn.conversation_id, turnId=turn.turn_id, retryable=retryable,
                    attempts=attempt + 1, errorType=type(error).__name__, detail=str(error)[:300],
                )
                return "done" if _is_permanent(error) else "failed"
        return "failed"

    def _is_stale(self, scope: _ScopeState, run_gen: int) -> bool:
        with self._lock:
            return self._closing or scope.generation != run_gen

    def _read_config(self, plugin_name: str) -> SessionPluginConfig:
        try:
            return self._config_reader(plugin_name)
        except Exception:
            return SessionPluginConfig()

    def _record_completed(self, key: tuple[str, str, str, str]) -> None:
        with self._lock:
            self._completed[key] = None
            self._completed.move_to_end(key)
            while len(self._completed) > self._cache_size:
                self._completed.popitem(last=False)

    def _log(self, level: str, event: str, **fields: object) -> None:
        if self._logger is not None:
            self._logger(level, "daemon", event, **fields)


__all__ = ["SESSION_PLUGIN_EVENTS", "SessionPluginHost", "require_active_turn"]
